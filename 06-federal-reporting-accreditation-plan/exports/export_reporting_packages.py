"""Platform-importable export generator for IPEDS DCS, CGS, U.S. News, NSF SED, CDS, CUPA-HR, Delaware, and SAM."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb
from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DUCKDB_PATH = REPO_ROOT / "data" / "university_lakehouse.duckdb"
EXPORT_DIR = REPO_ROOT / "data" / "exports" / "reporting_packages"


ALLOWED_EXPORT_TABLES: frozenset[str] = frozenset(
    {
        "main_gold.mart_ipeds_dcs_key_value_upload",
        "main_gold.mart_cgs_graduate_survey",
        "main_gold.mart_usnews_ranking_extract",
        "main_gold.mart_nsf_sed_summary",
        "main_gold.mart_cds_full_extract",
        "main_gold.mart_cupahr_faculty_survey",
        "main_gold.mart_delaware_cost_study",
        "main_gold.mart_sam_outcomes",
        "main_gold.mart_nsf_sed_doctoral_extract",
    }
)


def _fetch_table(con: duckdb.DuckDBPyConnection, fq_table: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    if fq_table not in ALLOWED_EXPORT_TABLES:
        raise ValueError(f"Disallowed reporting export table: {fq_table!r}")
    rel = con.execute(f"SELECT * FROM {fq_table}")
    cols = [d[0] for d in rel.description]
    return cols, rel.fetchall()


def _write_csv(path: Path, cols: list[str], rows: list[tuple[Any, ...]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        writer.writerows(rows)


def _write_json(path: Path, cols: list[str], rows: list[tuple[Any, ...]]) -> None:
    records = [dict(zip(cols, row, strict=True)) for row in rows]
    path.write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_all_reporting_packages(
    duckdb_path: Path = DUCKDB_PATH,
    out_dir: Path = EXPORT_DIR,
    include_restricted_sed: bool = False,
) -> Path:
    r"""Export platform-ready IPEDS DCS and national survey deliverables with SHA-256 provenance."""
    out_dir.mkdir(parents=True, exist_ok=True)
    con = connect_duckdb(duckdb_path, read_only=True)
    artifacts: list[dict[str, Any]] = []

    try:
        dcs_cols, dcs_rows = _fetch_table(
            con,
            "main_gold.mart_ipeds_dcs_key_value_upload",
        )
        kv_idx = dcs_cols.index("kv_record")
        dcs_path = out_dir / "ipeds_dcs_batch_upload.txt"
        dcs_path.write_text(
            "\n".join(str(r[kv_idx]) for r in dcs_rows) + ("\n" if dcs_rows else ""),
            encoding="utf-8",
        )
        artifacts.append(
            {
                "platform": "NCES_IPEDS_DCS",
                "file": dcs_path.name,
                "sensitivity_level": "L1_Public",
                "rows": len(dcs_rows),
                "sha256": _sha256_file(dcs_path),
            }
        )

        package_specs: list[tuple[str, str, str, str, tuple[str, ...]]] = [
            (
                "CGS_GRE_Graduate_Survey",
                "main_gold.mart_cgs_graduate_survey",
                "cgs_graduate_survey",
                "L2_Internal",
                ("csv", "json"),
            ),
            (
                "USNews_Statistical_Survey",
                "main_gold.mart_usnews_ranking_extract",
                "usnews_statistical_survey",
                "L1_Public",
                ("csv", "json"),
            ),
            (
                "NSF_SED_Summary",
                "main_gold.mart_nsf_sed_summary",
                "nsf_sed_summary",
                "L2_Internal",
                ("json",),
            ),
            (
                "Common_Data_Set_Complete",
                "main_gold.mart_cds_full_extract",
                "cds_complete_sections",
                "L1_Public",
                ("json",),
            ),
            (
                "CUPA_HR_Faculty_Survey",
                "main_gold.mart_cupahr_faculty_survey",
                "cupahr_faculty_survey",
                "L2_Internal",
                ("csv",),
            ),
            (
                "Delaware_Cost_Study",
                "main_gold.mart_delaware_cost_study",
                "delaware_cost_study",
                "L2_Internal",
                ("csv",),
            ),
            (
                "Student_Achievement_Measure",
                "main_gold.mart_sam_outcomes",
                "sam_outcomes",
                "L2_Internal",
                ("csv",),
            ),
        ]

        for platform, fq_table, stem, sensitivity, formats in package_specs:
            cols, rows = _fetch_table(con, fq_table)
            for fmt in formats:
                out_file = out_dir / f"{stem}.{fmt}"
                if fmt == "csv":
                    _write_csv(out_file, cols, rows)
                else:
                    _write_json(out_file, cols, rows)
                artifacts.append(
                    {
                        "platform": platform,
                        "file": out_file.name,
                        "sensitivity_level": sensitivity,
                        "rows": len(rows),
                        "sha256": _sha256_file(out_file),
                    }
                )

        if include_restricted_sed:
            sed_cols, sed_rows = _fetch_table(con, "main_gold.mart_nsf_sed_doctoral_extract")
            sed_path = out_dir / "nsf_sed_doctoral_roster_RESTRICTED.csv"
            _write_csv(sed_path, sed_cols, sed_rows)
            artifacts.append(
                {
                    "platform": "NSF_SED_Unit_Record",
                    "file": sed_path.name,
                    "sensitivity_level": "L4_Restricted",
                    "rows": len(sed_rows),
                    "sha256": _sha256_file(sed_path),
                }
            )
    finally:
        con.close()

    manifest_path = out_dir / "reporting_packages_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "duckdb_source": str(duckdb_path),
                "include_restricted_sed": include_restricted_sed,
                "artifacts": artifacts,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return manifest_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Export IPEDS DCS and national reporting platform packages.")
    parser.add_argument("--duckdb-path", type=Path, default=DUCKDB_PATH)
    parser.add_argument("--out-dir", type=Path, default=EXPORT_DIR)
    parser.add_argument(
        "--include-restricted-sed",
        action="store_true",
        help="Include L4_Restricted unit-record NSF Survey of Earned Doctorates doctoral roster.",
    )
    args = parser.parse_args()
    manifest = export_all_reporting_packages(
        duckdb_path=args.duckdb_path,
        out_dir=args.out_dir,
        include_restricted_sed=args.include_restricted_sed,
    )
    print(f"Exported reporting packages manifest to {manifest}")


if __name__ == "__main__":
    main()
