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
    """Fetch column names and all rows from a fully-qualified DuckDB table.

    Args:
        con: Open read-only DuckDB connection.
        fq_table: Fully-qualified ``schema.table`` identifier.

    Returns:
        Tuple of ``(column_names, row_tuples)``.
    """
    if fq_table not in ALLOWED_EXPORT_TABLES:
        raise ValueError(f"Disallowed reporting export table: {fq_table!r}")
    # Query complete table and preserve column order from cursor metadata.
    rel = con.execute(f"SELECT * FROM {fq_table}")
    cols = [d[0] for d in rel.description]
    return cols, rel.fetchall()


def _write_csv(path: Path, cols: list[str], rows: list[tuple[Any, ...]]) -> None:
    """Serialize ``rows`` with header ``cols`` to UTF-8 CSV at ``path``.

    Args:
        path: Output CSV file path.
        cols: Ordered column header names.
        rows: Row value tuples matching ``cols``.
    """
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        writer.writerows(rows)


def _write_json(path: Path, cols: list[str], rows: list[tuple[Any, ...]]) -> None:
    """Serialize ``rows`` to pretty-printed JSON object records at ``path``.

    Args:
        path: Output JSON file path.
        cols: Column keys zipped onto each row tuple.
        rows: Row value tuples matching ``cols``.
    """
    # Zip column headers strictly onto row tuples and coerce non-JSON scalars via `str`.
    records = [dict(zip(cols, row, strict=True)) for row in rows]
    path.write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")


def _sha256_file(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 checksum of file ``path``.

    Args:
        path: Existing artifact file path.

    Returns:
        64-character hex SHA-256 digest string.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_all_reporting_packages(
    duckdb_path: Path = DUCKDB_PATH,
    out_dir: Path = EXPORT_DIR,
    include_restricted_sed: bool = False,
) -> Path:
    r"""Export platform-ready IPEDS DCS and national survey deliverables with SHA-256 provenance.

    Args:
        duckdb_path: Source DuckDB lakehouse path.
        out_dir: Output directory for generated flat files and manifest JSON.
        include_restricted_sed: When ``True``, also export the ``L4_Restricted``
            unit-record NSF Survey of Earned Doctorates doctoral roster.

    Returns:
        Path to the generated ``reporting_packages_manifest.json`` file.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    # Open read-only DuckDB connection so BI/Dagster readers are never blocked.
    con = connect_duckdb(duckdb_path, read_only=True)
    artifacts: list[dict[str, Any]] = []

    # Load unified governance manifest and active taxonomy to tag exported package sensitivity dynamically.
    from eduoss.contracts.governance import load_classification_taxonomy, load_governance_manifest

    gov = load_governance_manifest(repo_root=REPO_ROOT)
    tax = load_classification_taxonomy(repo_root=REPO_ROOT)

    def _model_sensitivity(fq_table: str, default_level: int = 2) -> str:
        """Resolve a Gold model's declared sensitivity tag or fall back to taxonomy level `default_level`.

        Args:
            fq_table: Fully qualified `<schema>.<table>` model key.
            default_level: Fallback 1-based sensitivity tier rank when unlisted.

        Returns:
            Canonical sensitivity tier label string.
        """
        spec = gov.models.get(fq_table)
        if spec and spec.sensitivity_level:
            return spec.sensitivity_level
        return tax.tag_for_level("sensitivity", default_level)

    try:
        # Export NCES IPEDS DCS key-value upload batch file (`L1_Public`).
        dcs_cols, dcs_rows = _fetch_table(
            con,
            "main_gold.mart_ipeds_dcs_key_value_upload",
        )
        # Resolve `kv_record` column index and destination text file path.
        kv_idx = dcs_cols.index("kv_record")
        dcs_path = out_dir / "ipeds_dcs_batch_upload.txt"
        # Write one `kv_record` line per statutory variable with trailing newline.
        dcs_path.write_text(
            "\n".join(str(r[kv_idx]) for r in dcs_rows) + ("\n" if dcs_rows else ""),
            encoding="utf-8",
        )
        # Append hashed provenance record for this survey deliverable.
        artifacts.append(
            {
                # Record NCES IPEDS DCS batch artifact metadata and SHA-256 digest.
                "platform": "NCES_IPEDS_DCS",
                "file": dcs_path.name,
                "sensitivity_level": _model_sensitivity("main_gold.mart_ipeds_dcs_key_value_upload", 1),
                # Store row count and SHA-256 checksum for manifest provenance.
                "rows": len(dcs_rows),
                "sha256": _sha256_file(dcs_path),
            }
        )

        # Declarative list of national survey Gold marts and target output formats.
        package_specs: list[tuple[str, str, str, tuple[str, ...]]] = [
            ("CGS_GRE_Graduate_Survey", "main_gold.mart_cgs_graduate_survey", "cgs_graduate_survey", ("csv", "json")),
            # Council of Graduate Schools / GRE survey (`L2_Internal`, CSV + JSON).
            ("USNews_Statistical_Survey", "main_gold.mart_usnews_ranking_extract", "usnews_statistical_survey", ("csv", "json")),
            ("NSF_SED_Summary", "main_gold.mart_nsf_sed_summary", "nsf_sed_summary", ("json",)),
            ("Common_Data_Set_Complete", "main_gold.mart_cds_full_extract", "cds_complete_sections", ("json",)),
            # Internal institutional sensitivity tier with dual CSV/JSON outputs.
            ("CUPA_HR_Faculty_Survey", "main_gold.mart_cupahr_faculty_survey", "cupahr_faculty_survey", ("csv",)),
            ("Delaware_Cost_Study", "main_gold.mart_delaware_cost_study", "delaware_cost_study", ("csv",)),
            ("Student_Achievement_Measure", "main_gold.mart_sam_outcomes", "sam_outcomes", ("csv",)),
        ]

        # Materialize each survey mart in its requested CSV/JSON formats and hash it.
        for platform, fq_table, stem, formats in package_specs:
            cols, rows = _fetch_table(con, fq_table)
            sensitivity = _model_sensitivity(fq_table, 2)
            for fmt in formats:
                # Write requested CSV or JSON deliverable for this survey mart.
                out_file = out_dir / f"{stem}.{fmt}"
                if fmt == "csv":
                    _write_csv(out_file, cols, rows)
                else:
                    _write_json(out_file, cols, rows)
                # Tag manifest entry as `L4_Restricted` for downstream DLP handling.
                artifacts.append(
                    {
                        "platform": platform,
                        "file": out_file.name,
                        "sensitivity_level": sensitivity,
                        # Include row count and SHA-256 digest in manifest entry.
                        "rows": len(rows),
                        "sha256": _sha256_file(out_file),
                    }
                )

        # Export L4_Restricted NSF SED unit-record roster only when explicitly requested.
        if include_restricted_sed:
            sed_cols, sed_rows = _fetch_table(con, "main_gold.mart_nsf_sed_doctoral_extract")
            sed_path = out_dir / "nsf_sed_doctoral_roster_RESTRICTED.csv"
            # Write restricted CSV and append its SHA-256 digest to manifest artifacts.
            _write_csv(sed_path, sed_cols, sed_rows)
            # Register restricted SED package metadata alongside aggregate federal exports.
            artifacts.append(
                {
                    "platform": "NSF_SED_Unit_Record",
                    "file": sed_path.name,
                    # Resolve restricted unit-record sensitivity tier from GovernanceManifest.
                    "sensitivity_level": _model_sensitivity(
                        "main_gold.mart_nsf_sed_doctoral_extract",
                        len(tax.sensitivity_levels),
                    ),
                    # Include unit-record row count and SHA-256 digest.
                    "rows": len(sed_rows),
                    "sha256": _sha256_file(sed_path),
                }
            )
    finally:
        con.close()

    # Write combined SHA-256 provenance manifest referencing all exported packages.
    manifest_path = out_dir / "reporting_packages_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                # Record DuckDB source path, restricted flag, and hashed artifact list.
                "duckdb_source": str(duckdb_path),
                "include_restricted_sed": include_restricted_sed,
                "artifacts": artifacts,
            },
            # Format provenance JSON cleanly with 2-space indent.
            indent=2,
        ),
        encoding="utf-8",
    )
    return manifest_path


def main(argv: list[str] | None = None) -> None:
    """Parse CLI flags and generate all national reporting platform packages.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.
    """
    parser = argparse.ArgumentParser(description="Export IPEDS DCS and national reporting platform packages.")
    parser.add_argument("--duckdb-path", type=Path, default=DUCKDB_PATH)
    parser.add_argument("--out-dir", type=Path, default=EXPORT_DIR)
    # Gate L4_Restricted unit-record SED doctoral roster behind explicit opt-in flag.
    parser.add_argument(
        "--include-restricted-sed",
        # Store boolean opt-in flag for unit-record NSF SED doctoral roster.
        action="store_true",
        help="Include L4_Restricted unit-record NSF Survey of Earned Doctorates doctoral roster.",
    )
    # Parse CLI flags and write exported statutory reporting manifest.
    args = parser.parse_args(argv)
    manifest = export_all_reporting_packages(
        duckdb_path=args.duckdb_path,
        out_dir=args.out_dir,
        # Forward restricted SED opt-in flag into exporter routine.
        include_restricted_sed=args.include_restricted_sed,
    )
    print(f"Exported reporting packages manifest to {manifest}")


if __name__ == "__main__":
    main()
