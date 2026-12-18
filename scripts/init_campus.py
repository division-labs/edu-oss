#!/usr/bin/env python3
"""Progressive Tier 1-3 Campus Onboarding & Crosswalk Seed Wizard (`make init-campus`, Issue #11)."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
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
    r"""Validate existence, headers, and statutory formatting of all onboarding seed CSVs."""
    errors: list[str] = []
    all_expected = set(CUSTOMIZABLE_SEEDS) | set(STATUTORY_STANDARD_SEEDS)
    for fname in sorted(all_expected):
        fpath = seeds_dir / fname
        if not fpath.exists():
            errors.append(f"Missing required seed file: {fpath}")
            continue
        with fpath.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                errors.append(f"Seed file {fname} has no CSV header.")
                continue
            rows = list(reader)
            if fname == "seed_campuses.csv":
                if not rows:
                    errors.append("seed_campuses.csv must contain at least one campus row.")
                for idx, row in enumerate(rows, start=1):
                    unitid = (row.get("ipeds_unitid") or "").strip()
                    if not re.fullmatch(r"\d{6}", unitid):
                        errors.append(
                            f"seed_campuses.csv row {idx}: invalid ipeds_unitid={unitid!r} (expected 6 digits)."
                        )
            elif fname == "seed_program_plan_crosswalk.csv":
                for idx, row in enumerate(rows, start=1):
                    cip = (row.get("cip_code_6") or "").strip()
                    if not re.fullmatch(r"\d{2}\.\d{4}", cip):
                        errors.append(
                            f"seed_program_plan_crosswalk.csv row {idx}: invalid cip_code_6={cip!r} (expected NN.NNNN)."
                        )
    return errors


def configure_campus_seed(
    unitid: str,
    seeds_dir: Path = SEEDS_DIR,
    campus_code: str = "CAMP_01",
    campus_name: str | None = None,
    institution_code: str | None = None,
    opeid: str | None = None,
) -> Path:
    r"""Update IPEDS UNITID (and optional institution/OPEID metadata) in `seed_campuses.csv`."""
    if not re.fullmatch(r"\d{6}", unitid.strip()):
        raise ValueError(f"Invalid IPEDS UNITID {unitid!r}; expected exactly 6 digits.")
    if opeid is not None and not re.fullmatch(r"\d{8}", opeid.strip()):
        raise ValueError(f"Invalid OPEID {opeid!r}; expected exactly 8 digits.")

    csv_path = seeds_dir / "seed_campuses.csv"
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    updated = False
    for row in rows:
        row["ipeds_unitid"] = unitid.strip()
        if institution_code:
            row["institution_code"] = institution_code.strip()
        if row.get("campus_code") == campus_code:
            updated = True
            if campus_name:
                row["campus_name"] = campus_name.strip()
            if opeid:
                row["opeid"] = opeid.strip()
    if not updated and rows:
        if campus_name:
            rows[0]["campus_name"] = campus_name.strip()
        if opeid:
            rows[0]["opeid"] = opeid.strip()

    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return csv_path


def write_campus_env_settings(
    env_path: Path,
    source_erp: str,
    ingestion_target: str,
    ingestion_tier: int,
) -> None:
    r"""Idempotently set non-secret campus routing variables in `.env`."""
    updates = {
        "SOURCE_MODE": "campus",
        "SOURCE_ERP": source_erp,
        "INGESTION_TARGET": ingestion_target,
        "INGESTION_TIER": str(ingestion_tier),
    }
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    seen: set[str] = set()
    out_lines: list[str] = []
    for line in lines:
        matched = False
        for k, v in updates.items():
            if line.startswith(f"{k}="):
                out_lines.append(f"{k}={v}")
                seen.add(k)
                matched = True
                break
        if not matched:
            out_lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            out_lines.append(f"{k}={v}")
    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def generate_onboarding_checklist(
    source_erp: str,
    ingestion_target: str,
    ingestion_tier: int,
    unitid: str,
    seeds_dir: Path = SEEDS_DIR,
    out_path: Path = CHECKLIST_PATH,
) -> Path:
    r"""Validate seeds and emit the Progressive Tier 1-3 campus onboarding checklist JSON."""
    seed_errors = validate_seeds(seeds_dir=seeds_dir)
    if seed_errors:
        raise ValueError("Seed validation failed:\n  - " + "\n  - ".join(seed_errors))

    active_custom_seeds = [
        {"file": fname, "min_tier": min_t, "purpose": desc}
        for fname, (min_t, desc) in CUSTOMIZABLE_SEEDS.items()
        if min_t <= ingestion_tier
    ]
    payload = {
        "source_mode": "campus",
        "source_erp": source_erp,
        "ingestion_target": ingestion_target,
        "ingestion_tier": ingestion_tier,
        "ipeds_unitid": unitid,
        "customizable_seeds": active_custom_seeds,
        "statutory_standard_seeds": STATUTORY_STANDARD_SEEDS,
        "unlocked_deliverables": TIER_UNLOCKS[ingestion_tier],
        "next_steps": [
            "Review & customize active seed CSVs under 02-elt-and-orchestration/university_analytics/seeds/.",
            "Set ERP connection credentials via *_FILE Docker secrets or .env (never commit secrets).",
            f"Run Bronze ingestion & pre-dbt contract gate for SOURCE_ERP={source_erp}, INGESTION_TIER={ingestion_tier}.",
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure Progressive Tier 1-3 campus onboarding & seeds.")
    parser.add_argument("--erp", choices=CAMPUS_ERPS, default="banner")
    parser.add_argument("--target", choices=INGESTION_TARGETS, default="lakehouse")
    parser.add_argument("--tier", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--unitid", default="100001")
    parser.add_argument("--opeid", default=None)
    parser.add_argument("--institution-code", default=None)
    parser.add_argument("--campus-name", default=None)
    parser.add_argument("--seeds-dir", type=Path, default=SEEDS_DIR)
    parser.add_argument("--checklist-out", type=Path, default=CHECKLIST_PATH)
    parser.add_argument("--env-path", type=Path, default=REPO_ROOT / ".env")
    parser.add_argument("--write-env", action="store_true")
    parser.add_argument("--update-unitid", action="store_true")
    parser.add_argument("--non-interactive", action="store_true")
    args = parser.parse_args(argv)

    erp = args.erp
    target = args.target
    tier = args.tier
    unitid = args.unitid
    update_unitid = args.update_unitid
    write_env = args.write_env

    if not args.non_interactive and sys.stdin.isatty():
        erp_in = input(f"Campus ERP ({'/'.join(CAMPUS_ERPS)}) [{erp}]: ").strip().lower()
        if erp_in in CAMPUS_ERPS:
            erp = erp_in
        tier_in = input(f"Progressive Ingestion Tier (1=Core, 2=+Retention/HR, 3=Full) [{tier}]: ").strip()
        if tier_in in {"1", "2", "3"}:
            tier = int(tier_in)
        target_in = input(f"Ingestion Target (lakehouse/postgres_ods) [{target}]: ").strip().lower()
        if target_in in INGESTION_TARGETS:
            target = target_in
        unitid_in = input(f"6-digit IPEDS UNITID [{unitid}]: ").strip()
        if unitid_in:
            unitid = unitid_in
            update_unitid = True
        env_in = input("Write SOURCE_MODE/SOURCE_ERP/INGESTION_TARGET/INGESTION_TIER to .env? [y/N]: ").strip().lower()
        if env_in in {"y", "yes"}:
            write_env = True

    if update_unitid:
        configure_campus_seed(
            unitid=unitid,
            seeds_dir=args.seeds_dir,
            campus_name=args.campus_name,
            institution_code=args.institution_code,
            opeid=args.opeid,
        )
    if write_env:
        write_campus_env_settings(args.env_path, erp, target, tier)

    out = generate_onboarding_checklist(
        source_erp=erp,
        ingestion_target=target,
        ingestion_tier=tier,
        unitid=unitid,
        seeds_dir=args.seeds_dir,
        out_path=args.checklist_out,
    )
    print(f"Campus onboarding checklist written to {out}")
    for item in TIER_UNLOCKS[tier]:
        print(f"  - Unlocks: {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
