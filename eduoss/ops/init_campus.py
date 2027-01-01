#!/usr/bin/env python3
"""Progressive Tier 1-3 Campus Onboarding & Crosswalk Seed Wizard (`make init-campus`, Issue #11)."""

from __future__ import annotations

from eduoss.core.clients import get_http_session
from eduoss.core.urls import resolve_internal_service_url

import argparse
import csv
import json
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.contracts.provision import (
    check_secret_refs_present,
    load_provision_config,
    provision_to_env_overrides,
    write_campuses_seed,
)

SEEDS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "seeds"
CHECKLIST_PATH = REPO_ROOT / "data" / "exports" / "campus_onboarding_checklist.json"

CAMPUS_ERPS = ("banner", "ethos", "peoplesoft", "jenzabar", "csv")
INGESTION_TARGETS = ("lakehouse", "postgres_ods")

CUSTOMIZABLE_SEEDS: dict[str, tuple[int, str]] = {
    "seed_campuses.csv": (1, "Maps campus codes to institutional IPEDS UNITID, OPEID, and state campus codes."),
    "seed_program_plan_crosswalk.csv": (1, "Maps local program/plan/subplan codes to 6-digit CIP, HEGIS, and IPEDS award level."),
    "seed_reg_status_crosswalk.csv": (1, "Maps ERP registration status codes to counts_in_census and withdrawal flags."),
    "seed_enrollment_status_crosswalk.csv": (1, "Maps ERP term enrollment status codes to census and withdrawal flags."),
    "seed_residency_crosswalk.csv": (1, "Maps campus residency codes to State SLDS codes and tuition tiers."),
    "seed_term_calendar_overrides.csv": (1, "Optional Registrar-governed census_date and midterm_date overrides per term/career."),
    "seed_tuition_rates.csv": (3, "Effective-dated gross tuition and mandatory fee schedules for NTR modeling."),
    "seed_charge_codes.csv": (3, "Maps Bursar detail/item codes to tuition, fee, waiver, R2T4, housing, and meal classes."),
}

STATUTORY_STANDARD_SEEDS: dict[str, str] = {
    "seed_ipeds_race_ethnicity.csv": "Federal NCES 1-9 race/ethnicity reporting categories.",
    "seed_fte_rules.csv": "Parameterized FTE divisors (IPEDS EF, CDS 1/3, Budget capped, Term SCH, IPEDS E12).",
    "seed_act_sat_concordance.csv": "Official 2018 ACT / College Board concordance table.",
}

TIER_UNLOCKS: dict[int, list[str]] = {
    1: [
        "Census Headcount & SCH (mart_census_control_totals, sem_enrollment_kpis)",
        "Parameterized FTE Reconciliation (mart_fte_reconciliation)",
        "IPEDS Fall Enrollment & 12-Month Instructional Activity (mart_ipeds_ef_comprehensive, mart_ipeds_e12_instructional)",
        "State SLDS Unit-Record Export + 10-Rule Edit Checks",
    ],
    2: [
        "All Tier 1 deliverables",
        "IPEDS Retention & Graduation Rates (mart_ipeds_retention, mart_ipeds_completions_c)",
        "Gateway Course Bottlenecks & DFW Rates (mart_course_bottlenecks)",
        "Faculty Workload, IPEDS HR, CUPA-HR & Delaware Cost Study",
        "Transfer Credit Mobility & Bursar/Academic Hold Risk (mart_transfer_articulation, mart_student_risk_holds)",
    ],
    3: [
        "All Tier 1 & Tier 2 deliverables",
        "Bursar-Reconciled Net Tuition Revenue & IPEDS Finance / SFA",
        "Complete Common Data Set (Sections B-I), U.S. News, CGS/GRE & NSF SED",
        "Admissions Superscoring, Space Utilization, Housing/Auxiliary, Advancement VSE & NACE Outcomes",
    ],
}


def validate_seeds(seeds_dir: Path = SEEDS_DIR) -> list[str]:
    r"""Validate existence, headers, and statutory formatting of all onboarding seed CSVs.

    Args:
        seeds_dir: Directory containing dbt institutional crosswalk seed CSV files.

    Returns:
        List of human-readable validation error strings (empty when all seeds pass).
    """
    # Check every customizable and statutory seed CSV for presence, header, and format rules.
    errors: list[str] = []
    all_expected = set(CUSTOMIZABLE_SEEDS) | set(STATUTORY_STANDARD_SEEDS)
    for fname in sorted(all_expected):
        fpath = seeds_dir / fname
        # Record missing seed files without aborting so all gaps are reported at once.
        if not fpath.exists():
            errors.append(f"Missing required seed file: {fpath}")
            continue
        # Parse CSV rows and enforce non-empty headers plus statutory code patterns.
        with fpath.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            # Fail validation if CSV header row is empty.
            if not reader.fieldnames:
                errors.append(f"Seed file {fname} has no CSV header.")
                continue
            # Materialize CSV rows to validate non-emptiness and per-row code formats.
            rows = list(reader)
            # Validate `seed_campuses.csv` row count and 6-digit IPEDS UNITID format.
            if fname == "seed_campuses.csv":
                # Require at least one institutional campus row.
                if not rows:
                    errors.append("seed_campuses.csv must contain at least one campus row.")
                # Enforce exact 6-digit numeric IPEDS UNITID on every campus row.
                for idx, row in enumerate(rows, start=1):
                    unitid = (row.get("ipeds_unitid") or "").strip()
                    # Report malformed IPEDS UNITID with 1-based CSV row index.
                    if not re.fullmatch(r"\d{6}", unitid):
                        errors.append(
                            f"seed_campuses.csv row {idx}: invalid ipeds_unitid={unitid!r} (expected 6 digits)."
                        )
            elif fname == "seed_program_plan_crosswalk.csv":
                # Enforce `NN.NNNN` 6-digit federal CIP 2020 format on every program mapping row.
                for idx, row in enumerate(rows, start=1):
                    cip = (row.get("cip_code_6") or "").strip()
                    # Report malformed 6-digit CIP code with 1-based CSV row index.
                    if not re.fullmatch(r"\d{2}\.\d{4}", cip):
                        errors.append(
                            f"seed_program_plan_crosswalk.csv row {idx}: invalid cip_code_6={cip!r} (expected NN.NNNN)."
                        )
    # Return accumulated seed validation errors (empty list when valid).
    return errors


def configure_campus_seed(
    unitid: str,
    seeds_dir: Path = SEEDS_DIR,
    campus_code: str = "CAMP_01",
    campus_name: str | None = None,
    institution_code: str | None = None,
    opeid: str | None = None,
) -> Path:
    r"""Update IPEDS UNITID (and optional institution/OPEID metadata) in ``seed_campuses.csv``.

    Args:
        unitid: 6-digit federal IPEDS institutional identifier.
        seeds_dir: Directory containing ``seed_campuses.csv``.
        campus_code: Target campus code row to update with name/OPEID.
        campus_name: Optional institutional campus display name override.
        institution_code: Optional shared institutional code applied across all rows.
        opeid: Optional 8-digit federal Title IV OPEID override.

    Returns:
        Path to the updated ``seed_campuses.csv`` file.

    Raises:
        ValueError: If ``unitid`` is not 6 digits or ``opeid`` is not 8 digits.
    """
    # Validate statutory 6-digit IPEDS UNITID and optional 8-digit OPEID format first.
    if not re.fullmatch(r"\d{6}", unitid.strip()):
        raise ValueError(f"Invalid IPEDS UNITID {unitid!r}; expected exactly 6 digits.")
    if opeid is not None and not re.fullmatch(r"\d{8}", opeid.strip()):
        raise ValueError(f"Invalid OPEID {opeid!r}; expected exactly 8 digits.")

    # Load existing `seed_campuses.csv` rows and column order.
    csv_path = seeds_dir / "seed_campuses.csv"
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        # Preserve original CSV column order while reading existing campus records.
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    # Apply institutional UNITID/code globally and campus-specific name/OPEID to matching row.
    updated = False
    for row in rows:
        # Stamp institutional IPEDS UNITID onto every campus row.
        row["ipeds_unitid"] = unitid.strip()
        # Apply shared institution_code across all campus rows when specified.
        if institution_code:
            row["institution_code"] = institution_code.strip()
        # Update display name and OPEID on the targeted `campus_code` row.
        if row.get("campus_code") == campus_code:
            updated = True
            # Overwrite campus name and OPEID on the matching campus row.
            if campus_name:
                row["campus_name"] = campus_name.strip()
            # Overwrite 8-digit OPEID when explicitly supplied.
            if opeid:
                row["opeid"] = opeid.strip()
    # Fall back to updating the first campus row if `campus_code` was not matched.
    if not updated and rows:
        if campus_name:
            rows[0]["campus_name"] = campus_name.strip()
        # Apply OPEID to first row when explicit `campus_code` wasn't found.
        if opeid:
            rows[0]["opeid"] = opeid.strip()

    # Write updated campus seed CSV preserving original header columns.
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        # Emit CSV header followed by all campus rows.
        writer.writeheader()
        writer.writerows(rows)
    return csv_path


def write_campus_env_settings(
    env_path: Path,
    source_erp: str,
    ingestion_target: str,
    ingestion_tier: int,
    extra_updates: dict[str, str] | None = None,
) -> None:
    r"""Idempotently set non-secret campus routing variables in ``.env``.

    Args:
        env_path: Path to target ``.env`` file.
        source_erp: Campus ERP identifier (e.g. ``"banner"``).
        ingestion_target: Storage target (``"lakehouse"`` or ``"postgres_ods"``).
        ingestion_tier: Progressive onboarding tier (``1``, ``2``, or ``3``).
        extra_updates: Optional additional ``KEY: VALUE`` overrides to upsert.
    """
    # Build target non-secret routing overrides merged with optional extra updates.
    updates = {
        "SOURCE_MODE": "campus",
        "SOURCE_ERP": source_erp,
        # Persist ingestion storage backend and progressive tier selection.
        "INGESTION_TARGET": ingestion_target,
        "INGESTION_TIER": str(ingestion_tier),
    }
    if extra_updates:
        updates.update(extra_updates)
    # Read existing `.env` lines and replace matching keys in place.
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    seen: set[str] = set()
    # Accumulate preserved and updated `.env` lines in original order.
    out_lines: list[str] = []
    for line in lines:
        matched = False
        # Replace line if its prefix matches any key in `updates`.
        for k, v in updates.items():
            if line.startswith(f"{k}="):
                out_lines.append(f"{k}={v}")
                # Track updated key so it isn't appended a second time below.
                seen.add(k)
                matched = True
                break
        # Keep unrelated existing `.env` lines untouched.
        if not matched:
            out_lines.append(line)
    # Append any new keys not previously present in `.env`.
    for k, v in updates.items():
        # Emit `KEY=VALUE` lines for variables missing from existing `.env`.
        if k not in seen:
            out_lines.append(f"{k}={v}")
    # Write trailing-newline-terminated `.env` file.
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def generate_onboarding_checklist(
    source_erp: str,
    ingestion_target: str,
    ingestion_tier: int,
    unitid: str,
    seeds_dir: Path = SEEDS_DIR,
    out_path: Path = CHECKLIST_PATH,
    campuses: list[dict[str, object]] | None = None,
    systems: list[dict[str, object]] | None = None,
) -> Path:
    r"""Validate seeds and emit the Progressive Tier 1-3 campus onboarding checklist JSON.

    Args:
        source_erp: Selected campus ERP system identifier.
        ingestion_target: Target warehouse/ODS mode.
        ingestion_tier: Progressive onboarding tier (``1``, ``2``, or ``3``).
        unitid: 6-digit primary IPEDS UNITID.
        seeds_dir: Directory containing dbt seed CSVs.
        out_path: Output JSON checklist path.
        campuses: Optional serialized campus metadata entries.
        systems: Optional serialized source system connector entries.

    Returns:
        Path to the generated checklist JSON file.

    Raises:
        ValueError: If ``validate_seeds`` detects missing or malformed seed CSVs.
    """
    # Validate all onboarding seed CSVs before emitting the onboarding checklist.
    seed_errors = validate_seeds(seeds_dir=seeds_dir)
    if seed_errors:
        raise ValueError("Seed validation failed:\n  - " + "\n  - ".join(seed_errors))

    # Filter customizable seed files down to those required at `ingestion_tier`.
    active_custom_seeds = [
        {"file": fname, "min_tier": min_t, "purpose": desc}
        for fname, (min_t, desc) in CUSTOMIZABLE_SEEDS.items()
        if min_t <= ingestion_tier
    ]
    # Assemble JSON checklist capturing tier deliverables, seeds, and next steps.
    payload = {
        "source_mode": "campus",
        "source_erp": source_erp,
        # Record storage backend, tier, and primary IPEDS institutional ID.
        "ingestion_target": ingestion_target,
        "ingestion_tier": ingestion_tier,
        "ipeds_unitid": unitid,
        # Include campus/system manifests and active crosswalk seeds for this tier.
        "campuses": campuses or [],
        "systems": systems or [],
        "customizable_seeds": active_custom_seeds,
        # Include statutory NCES/FTE/concordance seeds, unlocked marts, and operator actions.
        "statutory_standard_seeds": STATUTORY_STANDARD_SEEDS,
        "unlocked_deliverables": TIER_UNLOCKS[ingestion_tier],
        "next_steps": [
            "Review & customize active seed CSVs under 02-elt-and-orchestration/university_analytics/seeds/.",
            # Remind operators never to commit raw ERP credentials into git.
            "Set ERP connection credentials via *_FILE Docker secrets or .env (never commit secrets).",
            f"Run Bronze ingestion & pre-dbt contract gate for SOURCE_ERP={source_erp}, INGESTION_TIER={ingestion_tier}.",
        ],
    }
    # Write formatted JSON checklist to `data/exports/`.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out_path


SYNTHETIC_SIS_TABLES = (
    "adv_alumni_outcomes",
    "adv_gifts_pledges",
    "adv_constituents",
    "sis_meal_plan_assignments",
    "sis_housing_assignments",
    "ref_residence_halls",
    "sis_section_meetings",
    "ref_rooms",
    "ref_buildings",
    "gl_finance_transactions",
    "sis_student_payments",
    "sis_student_charges",
    "sis_student_prior_education",
    "sis_student_test_scores",
    "sis_advisor_assignments",
    "sis_student_holds",
    "sis_student_cohorts",
    "sis_section_instructors",
    "sis_registration_events",
    "sis_application_events",
    "sis_financial_aid_events",
    "sis_transfer_credits",
    "sis_degree_completions",
    "sis_admissions_applications",
    "sis_financial_aid_awards",
    "sis_student_registrations",
    "sis_class_sections",
    "sis_course_catalog",
    "sis_faculty_appointments",
    "sis_student_program_plan_stack",
    "sis_student_term_record",
    "sis_student_career",
    "sis_person_identity",
    "ref_tuition_rates",
    "ref_term_calendar",
    "xw_term_year",
    "ref_terms",
    "ref_campuses",
)

DEMO_FRAPPE_RAISERS = frozenset(
    {
        "dagster-alerts@eduoss.local",
        "provost_user@eduoss.local",
        "dean_eng_user@eduoss.local",
        "admissions-ops@eduoss.local",
    }
)
DEMO_SUBJECT_PREFIXES = (
    "[P1_Critical]",
    "[P2_Urgent]",
    "[P3_Standard]",
    "[P4_Strategic]",
    "[E2E-",
)


def _default_pg_truncate(env_map: dict[str, str], dry_run: bool) -> str:
    """Truncate synthetic OLTP Postgres SIS tables unless running in dry-run or DB is unreachable.

    Args:
        env_map: Merged environment variable mapping.
        dry_run: Return ``"dry_run"`` without connecting when ``True``.

    Returns:
        Status string (``"purged"``, ``"dry_run"``, or ``"skipped_unreachable"``).
    """
    import psycopg2

    # Return early in dry-run mode without opening a database socket.
    if dry_run:
        return "dry_run"
    # Attempt short-timeout Postgres connection and skip cleanly if DB is offline.
    try:
        conn = psycopg2.connect(
            host=env_map.get("SIS_POSTGRES_HOST", "127.0.0.1"),
            port=int(env_map.get("SIS_POSTGRES_PORT", "5432")),
            # Read database, user, and password from merged env map.
            dbname=env_map.get("SIS_POSTGRES_DB", "sis_oltp"),
            user=env_map.get("SIS_POSTGRES_USER", "sis_admin"),
            # Resolve OLTP admin password and enforce 3s connection timeout.
            password=env_map.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
            connect_timeout=3,
        )
    except psycopg2.OperationalError:
        return "skipped_unreachable"
    # Truncate all synthetic SIS tables atomically while preserving table DDL/policies.
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            # Restart identity sequences and cascade across FK-linked SIS tables.
            cur.execute(f"TRUNCATE TABLE {', '.join(SYNTHETIC_SIS_TABLES)} RESTART IDENTITY CASCADE;")
        conn.commit()
    finally:
        conn.close()
    return "purged"


def _default_minio_purge(env_map: dict[str, str], dry_run: bool) -> dict[str, int]:
    """Delete synthetic objects from Bronze/Silver/Gold MinIO buckets (or count in dry-run).

    Args:
        env_map: Merged environment variable mapping.
        dry_run: Count objects without deleting when ``True``.

    Returns:
        Dictionary mapping each bucket name to deleted object count (or ``-1`` on error).
    """
    from minio import Minio
    from minio.deleteobjects import DeleteObject
    from minio.error import S3Error
    from urllib3.exceptions import HTTPError as Urllib3HTTPError

    # Resolve target lakehouse buckets and construct root MinIO client.
    buckets = (
        env_map.get("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        env_map.get("MINIO_BUCKET_SILVER", "lakehouse-silver"),
        # Include Gold bucket alongside Bronze/Silver lakehouse buckets.
        env_map.get("MINIO_BUCKET_GOLD", "lakehouse-gold"),
    )
    endpoint = resolve_internal_service_url("minio", env=env_map)
    secure = endpoint.startswith("https://")
    host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
    # Initialize MinIO client for listing and bulk-removing objects per bucket.
    client = Minio(
        host,
        # Authenticate with MinIO root keys to purge Bronze/Silver/Gold prefixes.
        access_key=env_map.get("MINIO_ROOT_USER", "minioadmin"),
        secret_key=env_map.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    # Count and optionally remove all objects across Bronze, Silver, and Gold buckets.
    removed: dict[str, int] = {}
    for bucket in buckets:
        try:
            # Record 0 immediately if bucket hasn't been created yet.
            if not client.bucket_exists(bucket):
                removed[bucket] = 0
                continue
            # Materialize delete-object descriptors and execute batch deletion unless dry-run.
            objs = [DeleteObject(o.object_name) for o in client.list_objects(bucket, recursive=True) if o.object_name]
            removed[bucket] = len(objs)
            # Exhaust `remove_objects` iterator so MinIO batch delete actually executes.
            if objs and not dry_run:
                list(client.remove_objects(bucket, objs))
        except (S3Error, OSError, Urllib3HTTPError):
            # Mark unreachable/errored bucket with `-1` count without aborting purge.
            removed[bucket] = -1
    return removed


def _default_frappe_purge(env_map: dict[str, str], dry_run: bool) -> dict[str, int | str]:
    """Delete synthetic demo/E2E Frappe HD Tickets while keeping real institutional tickets intact.

    Args:
        env_map: Merged environment variable mapping.
        dry_run: Count matching demo tickets without deleting when ``True``.

    Returns:
        Dictionary containing ``status`` and ``deleted`` ticket count.
    """
    import requests

    # Sign into Frappe Helpdesk REST API using administrator credentials.
    frappe_url = resolve_internal_service_url("frappe", env=env_map)
    user = env_map.get("FRAPPE_USER", "Administrator")
    pw = env_map.get("FRAPPE_PASSWORD", "admin")
    # Open persistent requests session for ticket cleanup queries.
    sess = requests.Session()
    try:
        # Skip gracefully if Frappe Helpdesk is unreachable or rejects login.
        login = sess.post(f"{frappe_url}/api/method/login", data={"usr": user, "pwd": pw}, timeout=5)
        if not login.ok:
            return {"status": "skipped_unreachable", "deleted": 0}
        # Fetch up to 500 HD Ticket headers to identify synthetic demo raisers/subjects.
        res = sess.get(
            f"{frappe_url}/api/resource/HD Ticket",
            # Request only ticket name, subject, and raised_by fields.
            params={"fields": '["name","subject","raised_by"]', "limit_page_length": 500},
            timeout=10,
        )
        if not res.ok:
            return {"status": "skipped_error", "deleted": 0}
        # Delete only tickets matching known demo raiser emails or `[E2E-`/`[P1_Critical]` prefixes.
        deleted = 0
        for row in res.json().get("data", []):
            # Check raiser email and synthetic subject prefix before deleting.
            subj = str(row.get("subject", ""))
            raiser = str(row.get("raised_by", ""))
            if raiser in DEMO_FRAPPE_RAISERS or subj.startswith(DEMO_SUBJECT_PREFIXES):
                deleted += 1
                # Issue HTTP DELETE for synthetic ticket when not in dry-run preview.
                if not dry_run:
                    sess.delete(f"{frappe_url}/api/resource/HD Ticket/{row['name']}", timeout=10)
        return {"status": "dry_run" if dry_run else "purged", "deleted": deleted}
    except requests.RequestException:
        # Degrade gracefully when Frappe Helpdesk is unreachable during purge.
        return {"status": "skipped_unreachable", "deleted": 0}


def _default_mailpit_purge(env_map: dict[str, str], dry_run: bool) -> dict[str, int | str]:
    """Clear trapped synthetic messages from the local Mailpit inbox if running.

    Args:
        env_map: Merged environment variable mapping.
        dry_run: Count messages without clearing Mailpit when ``True``.

    Returns:
        Dictionary containing ``status`` and ``deleted`` message count.
    """
    import requests

    # Query Mailpit message count and delete all messages when not in dry-run mode.
    mailpit_url = resolve_internal_service_url("mailpit", env=env_map)
    try:
        info = get_http_session().get(f"{mailpit_url}/api/v1/messages", timeout=3)
        # Skip gracefully when local Mailpit container is not running.
        if not info.ok:
            return {"status": "skipped_unreachable", "deleted": 0}
        # Purge all Mailpit demo emails when total > 0 and live purge is active.
        total = int(info.json().get("total", 0) or 0)
        if total > 0 and not dry_run:
            get_http_session().delete(f"{mailpit_url}/api/v1/messages", json={"IDs": []}, timeout=5).raise_for_status()
        # Report dry-run vs purged message count.
        return {"status": "dry_run" if dry_run else "purged", "deleted": total}
    except requests.RequestException:
        return {"status": "skipped_unreachable", "deleted": 0}


def purge_synthetic_data(
    repo_root: Path = REPO_ROOT,
    env_map: dict[str, str] | None = None,
    dry_run: bool = False,
    pg_truncator: Callable[[dict[str, str], bool], str] | None = None,
    minio_purger: Callable[[dict[str, str], bool], dict[str, int]] | None = None,
    frappe_purger: Callable[[dict[str, str], bool], dict[str, int | str]] | None = None,
    mailpit_purger: Callable[[dict[str, str], bool], dict[str, int | str]] | None = None,
) -> dict[str, object]:
    r"""Cleanly wipe synthetic SIS, DuckDB, MinIO, Mailpit, and demo Frappe tickets while preserving structure.

    Args:
        repo_root: Repository root directory.
        env_map: Optional environment overrides layered above ``.env`` and ``os.environ``.
        dry_run: Preview purge targets without truncating tables or deleting objects/files.
        pg_truncator: Optional Postgres truncation callback for tests.
        minio_purger: Optional MinIO bucket purge callback for tests.
        frappe_purger: Optional Frappe ticket purge callback for tests.
        mailpit_purger: Optional Mailpit purge callback for tests.

    Returns:
        Summary dictionary reporting Postgres, DuckDB, MinIO, Frappe, Mailpit, and marker state.
    """
    # Merge `.env`, `os.environ`, and caller `env_map` before running purgers.
    merged_env = {**{k: v for k, v in dotenv_values(repo_root / ".env").items() if k and v is not None}, **os.environ}
    if env_map:
        merged_env.update(env_map)

    # Ensure `data/` directory exists before checking DuckDB files and markers.
    data_dir = repo_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Resolve live or injected purger callbacks for Postgres, MinIO, Frappe, and Mailpit.
    pg_fn = pg_truncator or _default_pg_truncate
    minio_fn = minio_purger or _default_minio_purge
    frappe_fn = frappe_purger or _default_frappe_purge
    mailpit_fn = mailpit_purger or _default_mailpit_purge

    # Execute purges across OLTP Postgres, S3 lakehouse buckets, Frappe, and Mailpit.
    pg_status = pg_fn(merged_env, dry_run)
    minio_removed = minio_fn(merged_env, dry_run)
    frappe_status = frappe_fn(merged_env, dry_run)
    mailpit_status = mailpit_fn(merged_env, dry_run)

    # Remove DuckDB warehouse/BI files and `.synthetic_initialized` marker under `data/` and `data/bi/`.
    removed_files: list[str] = []
    for search_dir in (data_dir, data_dir / "bi"):
        if not search_dir.is_dir():
            continue
        # Match DuckDB database/WAL artifacts and the synthetic bootstrap marker in each data dir.
        for pattern in ("university_lakehouse*.duckdb*", ".synthetic_initialized"):
            for fpath in sorted(search_dir.glob(pattern)):
                # Record filename and unlink unless running in dry-run mode.
                if fpath.is_file():
                    removed_files.append(fpath.name)
                    if not dry_run:
                        fpath.unlink()

    # Stamp `.campus_initialized` marker to guard against future synthetic re-runs.
    campus_marker = data_dir / ".campus_initialized"
    if not dry_run:
        # Write JSON marker locking workspace to `source_mode='campus'`.
        campus_marker.write_text(
            json.dumps(
                {
                    # Record UTC cutover timestamp and enforce campus source_mode lock.
                    "initialized_at_utc": datetime.now(UTC).isoformat(),
                    "purged_synthetic": True,
                    # Lock workspace marker strictly to `campus` mode.
                    "source_mode": "campus",
                },
                indent=2,
            )
            # Append trailing newline and write UTF-8 marker file.
            + "\n",
            encoding="utf-8",
        )

    # Return consolidated purge audit dictionary.
    return {
        "dry_run": dry_run,
        "postgres_status": pg_status,
        # Include removed DuckDB filenames, MinIO counts, and ticket/mail counts.
        "duckdb_removed": removed_files,
        "minio_removed": minio_removed,
        "frappe_status": frappe_status,
        # Surface Mailpit purge status and `.campus_initialized` marker path.
        "mailpit_status": mailpit_status,
        "campus_marker": str(campus_marker),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for configuring Tier 1-3 campus onboarding or purging synthetic data.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        Exit status code ``0``.
    """
    # Parse ERP, ingestion tier/target, UNITID, config JSON, and purge flags.
    parser = argparse.ArgumentParser(description="Configure Progressive Tier 1-3 campus onboarding & seeds.")
    parser.add_argument("--config", type=Path, default=None, help="Path to declarative eduoss.provision.json")
    parser.add_argument("--erp", choices=CAMPUS_ERPS, default=None)
    # Optional target, tier, and institutional identifier overrides.
    parser.add_argument("--target", choices=INGESTION_TARGETS, default=None)
    parser.add_argument("--tier", type=int, choices=(1, 2, 3), default=None)
    parser.add_argument("--unitid", default=None)
    parser.add_argument("--opeid", default=None)
    # Optional campus metadata, seed/checklist paths, `.env` write toggle, and synthetic purge mode.
    parser.add_argument("--institution-code", default=None)
    parser.add_argument("--campus-name", default=None)
    parser.add_argument("--seeds-dir", type=Path, default=SEEDS_DIR)
    parser.add_argument("--checklist-out", type=Path, default=CHECKLIST_PATH)
    # Control `.env` mutation, UNITID overwrite, interactive prompts, and synthetic purge dry-run.
    parser.add_argument("--env-path", type=Path, default=REPO_ROOT / ".env")
    parser.add_argument("--write-env", action="store_true")
    parser.add_argument("--update-unitid", action="store_true")
    # Disable TTY interactive prompts and add synthetic purge + dry-run switches.
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--purge-synthetic", action="store_true", help="Purge synthetic data and stamp .campus_initialized")
    parser.add_argument("--dry-run", action="store_true", help="Preview --purge-synthetic actions without modifying data")
    args = parser.parse_args(argv)

    # Handle `--purge-synthetic` workflow immediately when requested.
    if args.purge_synthetic:
        summary = purge_synthetic_data(repo_root=REPO_ROOT, dry_run=args.dry_run)
        print(json.dumps(summary, indent=2))
        return 0

    # Initialize defaults from CLI flags before merging optional `eduoss.provision.json`.
    erp = args.erp or "banner"
    target = args.target or "postgres_ods"
    tier = args.tier if args.tier is not None else 1
    # Fall back to placeholder IPEDS UNITID `100001` unless overridden by CLI/config.
    unitid = args.unitid or "100001"
    # Track optional seed/`.env` mutation flags and provision-derived metadata.
    update_unitid = args.update_unitid
    write_env = args.write_env
    extra_env_updates: dict[str, str] = {}
    # Prepare optional campus and upstream system summary lists for onboarding checklist.
    campuses_summary: list[dict[str, object]] = []
    systems_summary: list[dict[str, object]] = []

    # Load declarative provisioning manifest when `--config` is supplied.
    if args.config is not None:
        prov_cfg = load_provision_config(args.config)
        prov_env = provision_to_env_overrides(prov_cfg)
        # Apply manifest ERP, target, and tier defaults unless overridden by CLI flags.
        if args.erp is None and prov_env.get("SOURCE_ERP") in CAMPUS_ERPS:
            erp = prov_env["SOURCE_ERP"]
        if args.target is None and prov_env.get("INGESTION_TARGET") in INGESTION_TARGETS:
            target = prov_env["INGESTION_TARGET"]
        # Parse tier integer from provision overrides if CLI `--tier` was omitted.
        if args.tier is None and prov_env.get("INGESTION_TIER") in {"1", "2", "3"}:
            tier = int(prov_env["INGESTION_TIER"])
        # Sync `seed_campuses.csv` from `campuses[]` and select main campus IPEDS UNITID.
        if prov_cfg.campuses:
            # Write updated `seed_campuses.csv` unless running a dry-run preview.
            if not args.dry_run:
                write_campuses_seed(prov_cfg.campuses, args.seeds_dir)
            # Pick `is_main_campus` IPEDS UNITID (or first entry) when `--unitid` wasn't passed.
            if args.unitid is None:
                primary = next((c for c in prov_cfg.campuses if c.is_main_campus), prov_cfg.campuses[0])
                unitid = primary.ipeds_unitid
            # Serialize campus and upstream system models for the onboarding checklist JSON.
            campuses_summary = [c.model_dump() for c in prov_cfg.campuses]
        systems_summary = [s.model_dump() for s in prov_cfg.systems]
        # Forward selected runtime, OIDC, backup, and logging overrides into `.env`.
        for key in (
            # Per-source ingestion target overrides and Compose profile activation.
            "EDUOSS_SOURCE_TARGETS_JSON",
            "COMPOSE_PROFILES",
            "EDUOSS_PEAK_BLACKOUT_WINDOWS",
            "EDUOSS_DUCKDB_MEM_LIMIT",
            # DuckDB/dlt worker concurrency and OIDC issuer/client settings.
            "EDUOSS_DUCKDB_THREADS",
            "EDUOSS_DLT_WORKERS",
            "OIDC_ISSUER_URL",
            "OIDC_CLIENT_ID",
            # Routing mode, backup cron/retention, structured logging, and strict OM sync.
            "EDUOSS_ROUTING_MODE",
            "BACKUP_CRON_EXPRESSION",
            "BACKUP_RETENTION_DAYS",
            # Structured log formatting and OpenMetadata strict governance sync.
            "EDUOSS_LOG_FORMAT",
            "EDUOSS_LOG_LEVEL",
            "OM_STRICT_SYNC",
        ):
            # Copy non-empty provisioning overrides into the `.env` update map.
            if key in prov_env and prov_env[key]:
                extra_env_updates[key] = prov_env[key]
        # Preview campus onboarding plan and secret-ref preflight on `--dry-run`.
        if args.dry_run:
            # Merge `.env` with live environment to verify secret-ref presence without leaking values.
            merged_check = {**{k: v for k, v in dotenv_values(args.env_path).items() if k and v is not None}, **os.environ}
            # Count missing `secret_ref` env vars or `/run/secrets/` files.
            missing_count = len(check_secret_refs_present(prov_cfg, merged_check))
            # Build dry-run onboarding preview dictionary.
            plan = {
                "dry_run": True,
                "mode": prov_cfg.mode,
                # Summarize source mode, ERP, target, tier, and primary UNITID.
                "source_mode": prov_cfg.source_mode,
                "erp": erp,
                "target": target,
                "tier": tier,
                # Summarize campus/system counts and missing secret-ref preflight count.
                "unitid": unitid,
                "campuses_count": len(prov_cfg.campuses),
                "systems_count": len(prov_cfg.systems),
                "missing_secret_ref_count": missing_count,
                # Report boolean preflight check and derived `.env` updates.
                "secret_preflight_ok": missing_count == 0,
                "env_updates": {"SOURCE_MODE": "campus", "SOURCE_ERP": erp, "INGESTION_TARGET": target, "INGESTION_TIER": str(tier), **extra_env_updates},
            }
            # Emit dry-run onboarding plan JSON and return without modifying files.
            print(json.dumps(plan, indent=2))
            return 0

    # Prompt interactively for ERP, tier, target, UNITID, and `.env` update on TTY runs.
    if args.config is None and not args.non_interactive and sys.stdin.isatty():
        erp_in = input(f"Campus ERP ({'/'.join(CAMPUS_ERPS)}) [{erp}]: ").strip().lower()
        # Accept valid ERP choice or retain CLI/default value.
        if erp_in in CAMPUS_ERPS:
            erp = erp_in
        # Prompt for Progressive Ingestion Tier (1, 2, or 3).
        tier_in = input(f"Progressive Ingestion Tier (1=Core, 2=+Retention/HR, 3=Full) [{tier}]: ").strip()
        if tier_in in {"1", "2", "3"}:
            tier = int(tier_in)
        # Prompt for storage target (`lakehouse` vs `postgres_ods`).
        target_in = input(f"Ingestion Target (lakehouse/postgres_ods) [{target}]: ").strip().lower()
        # Accept valid ingestion target or retain default.
        if target_in in INGESTION_TARGETS:
            target = target_in
        # Prompt for 6-digit IPEDS UNITID and flag seed update if provided.
        unitid_in = input(f"6-digit IPEDS UNITID [{unitid}]: ").strip()
        if unitid_in:
            unitid = unitid_in
            update_unitid = True
        # Ask whether non-secret campus routing settings should be persisted to `.env`.
        env_in = input("Write SOURCE_MODE/SOURCE_ERP/INGESTION_TARGET/INGESTION_TIER to .env? [y/N]: ").strip().lower()
        if env_in in {"y", "yes"}:
            write_env = True

    # Apply requested updates to `seed_campuses.csv` and `.env`.
    if update_unitid:
        configure_campus_seed(
            unitid=unitid,
            seeds_dir=args.seeds_dir,
            # Forward optional campus name, institution code, and 8-digit OPEID.
            campus_name=args.campus_name,
            institution_code=args.institution_code,
            opeid=args.opeid,
        )
    # Persist non-secret campus routing variables into `.env` when `--write-env` is set.
    if write_env:
        write_campus_env_settings(args.env_path, erp, target, tier, extra_updates=extra_env_updates)

    # Validate seeds, emit onboarding checklist JSON, and list unlocked tier deliverables.
    out = generate_onboarding_checklist(
        source_erp=erp,
        ingestion_target=target,
        # Forward tier, UNITID, seed path, checklist output, and campus/system manifests.
        ingestion_tier=tier,
        unitid=unitid,
        seeds_dir=args.seeds_dir,
        out_path=args.checklist_out,
        # Include parsed campus and upstream system lists when loaded from `--config`.
        campuses=campuses_summary,
        systems=systems_summary,
    )
    # Print checklist path and unlocked analytical deliverables for the chosen tier.
    print(f"Campus onboarding checklist written to {out}")
    for item in TIER_UNLOCKS[tier]:
        print(f"  - Unlocks: {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
