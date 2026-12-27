#!/usr/bin/env python3
"""Synchronize OpenMetadata & dbt column classifications into downstream QA reference tables (#119)."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
DBT_ROOT = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
MANIFEST_PATH = DBT_ROOT / "target" / "manifest.json"
SEED_OUT_PATH = DBT_ROOT / "seeds" / "seed_column_governance.csv"

SENSITIVITY_RANK: dict[str, int] = {
    "L1_Public": 1,
    "L2_Internal": 2,
    "L3_Confidential": 3,
    "L4_Restricted": 4,
}
FERPA_RANK: dict[str, int] = {
    "T1_Non_FERPA": 1,
    "T2_Deidentified_Suppressed": 2,
    "T3_Directory_Info": 3,
    "T4_FERPA_Record": 4,
}
RANK_TO_SENSITIVITY = {v: k for k, v in SENSITIVITY_RANK.items()}
RANK_TO_FERPA = {v: k for k, v in FERPA_RANK.items()}

SCHEMA_FILE_DEFAULTS: tuple[tuple[str, str, Path], ...] = (
    ("main_silver_staging", "L3_Confidential", DBT_ROOT / "models" / "staging" / "schema.yml"),
    ("main_silver", "L3_Confidential", DBT_ROOT / "models" / "silver" / "schema.yml"),
    ("main_silver", "L3_Confidential", DBT_ROOT / "models" / "intermediate" / "schema.yml"),
    ("main_quarantine", "L3_Confidential", DBT_ROOT / "models" / "quarantine" / "schema.yml"),
    ("main_gold", "L2_Internal", DBT_ROOT / "models" / "marts" / "ir" / "schema.yml"),
    ("main_gold", "L2_Internal", DBT_ROOT / "models" / "marts" / "federal" / "schema.yml"),
    ("main_gold", "L2_Internal", DBT_ROOT / "models" / "marts" / "cds" / "schema.yml"),
    ("main_semantic", "L1_Public", DBT_ROOT / "models" / "semantic" / "schema.yml"),
)

SEED_FIELDNAMES = [
    "table_schema",
    "table_name",
    "column_name",
    "data_type",
    "sensitivity_level",
    "sensitivity_rank",
    "ferpa_tier",
    "ferpa_rank",
    "is_pii",
    "is_rhi",
    "is_phi",
    "is_ferpa_record",
    "is_title_iv",
    "glossary_terms",
    "domain_owner",
    "description",
    "source_authority",
]


def _extract_privacy_flags(
    regimes: list[str],
    table_ferpa: str,
    table_sens: str,
    col_name: str,
) -> dict[str, bool]:
    """Derive statutory privacy boolean flags (PII, RHI, PHI, FERPA, Title IV) for a column.

    Args:
        regimes: Regulatory regime tags declared in ``column_governance_catalog.yaml``.
        table_ferpa: Effective FERPA tier (``T1_Non_FERPA``..``T4_FERPA_Record``).
        table_sens: Effective sensitivity level (``L1_Public``..``L4_Restricted``).
        col_name: Column name in any case.

    Returns:
        Dictionary of five boolean flags consumed by ``dim_column_governance`` and
        EduAI's column-level QA join.
    """
    # Normalize regulatory regime tags and column name for deterministic pattern matching.
    regime_set = {r.strip().lower() for r in regimes}
    lname = col_name.lower()
    # Flag direct PII, Racial/Health Information (RHI), PHI, Title IV aid, and FERPA records.
    is_pii = "pii" in regime_set or lname in {"ssn_hash", "legal_first_name", "legal_last_name", "preferred_name", "birth_date", "university_id"}
    is_rhi = "rhi" in regime_set or "rhi" in lname or lname == "aapor_disposition_code"
    is_phi = "phi" in regime_set or "phi" in lname
    is_title_iv = "title_iv" in regime_set or lname in {"sai_index", "offered_amount", "accepted_amount", "disbursed_amount", "cancelled_amount", "cost_of_attendance", "is_pell_eligible"}
    # Only L3/L4 columns classified as T4_FERPA_Record count as restricted student education records.
    is_ferpa_rec = table_ferpa == "T4_FERPA_Record" and table_sens in {"L3_Confidential", "L4_Restricted"}
    # Return boolean map consumed by `dim_column_governance` and EduAI column QA.
    return {
        # PII flags direct identity attributes; RHI/PHI track survey & health privacy.
        "is_pii": is_pii,
        "is_rhi": is_rhi,
        "is_phi": is_phi,
        # FERPA record flag requires T4 education-record classification on L3/L4 layers.
        "is_ferpa_record": is_ferpa_rec,
        "is_title_iv": is_title_iv,
    }


def _collect_live_openmetadata_tags(om_base: str, headers: dict[str, str]) -> dict[tuple[str, str, str], dict[str, object]]:
    """Optionally read live OpenMetadata table & column tags/descriptions when server is reachable.

    Args:
        om_base: OpenMetadata REST API v1 base URL (e.g., ``http://127.0.0.1:8585/api/v1``).
        headers: Authenticated HTTP headers (including Bearer JWT) for OpenMetadata.

    Returns:
        Mapping ``{(schema_name, table_name, col_lower): {tags, description, data_type}}``.
    """
    overlay: dict[tuple[str, str, str], dict[str, object]] = {}
    after: str | None = None
    # Walk OpenMetadata cursor-paginated `/tables` endpoint (`after` cursor).
    while True:
        # Request table-level tags, columns, owners, and domain fields (100 rows/page).
        params: dict[str, str | int] = {"fields": "tags,columns,owners,domain", "limit": 100}
        if after:
            params["after"] = after
        # Fetch page of OpenMetadata table entities and iterate `data`.
        resp = requests.get(f"{om_base}/tables", headers=headers, params=params, timeout=15)
        resp.raise_for_status()
        body = resp.json()
        for tbl in body.get("data", []):
            # OpenMetadata FQNs use `<service>.<db>.<schema>.<table>` (4 dot segments).
            fqn = str(tbl.get("fullyQualifiedName") or "")
            parts = fqn.split(".")
            # Guard against malformed FQNs lacking `<service>.<db>.<schema>.<table>`.
            if len(parts) < 4:
                continue
            schema_name, table_name = parts[-2], parts[-1]
            # Inherit table-level tags onto every column alongside column-specific tags.
            t_tags = [str(t.get("tagFQN", "")) for t in tbl.get("tags", []) if isinstance(t, dict)]
            for col in tbl.get("columns", []) or []:
                cname = str(col.get("name") or "").lower()
                c_tags = [str(t.get("tagFQN", "")) for t in col.get("tags", []) if isinstance(t, dict)]
                # Record merged tag FQNs, description, and SQL dataType per column.
                overlay[(schema_name, table_name, cname)] = {
                    "tags": t_tags + c_tags,
                    "description": str(col.get("description") or ""),
                    "data_type": str(col.get("dataType") or ""),
                }
        # Advance cursor or exit loop once OpenMetadata returns no `paging.after` token.
        after = (body.get("paging") or {}).get("after")
        if not after:
            break
    return overlay


def build_column_governance_rows(
    catalog_path: Path = CATALOG_PATH,
    manifest_path: Path = MANIFEST_PATH,
    om_overlay: dict[tuple[str, str, str], dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Build deterministic downstream column governance classification records.

    Merges ``column_governance_catalog.yaml``, dbt ``schema.yml`` files, compiled
    ``target/manifest.json`` nodes, and optional live OpenMetadata API tags into
    one sorted CSV dataset backing ``dim_column_governance``.

    INVARIANT: Certified ``L1_Public`` and ``L2_Internal`` models always clear
    row-level PII/RHI/PHI/TitleIV flags because only aggregate/de-identified
    metrics may leave ``L3``/``L4`` layers.

    Args:
        catalog_path: Path to ``column_governance_catalog.yaml``.
        manifest_path: Path to compiled dbt ``target/manifest.json``.
        om_overlay: Optional ``{(schema, table, col): metadata}`` dictionary
            fetched from a live OpenMetadata server.

    Returns:
        Sorted list of row dicts matching ``SEED_FIELDNAMES``.
    """
    # Load curated column classification YAML and prepare deduplicated `(schema, table, col)` map.
    col_catalog: dict[str, dict[str, object]] = (
        # Read `columns` mapping from `column_governance_catalog.yaml` if present.
        yaml.safe_load(catalog_path.read_text(encoding="utf-8")).get("columns", {})
        if catalog_path.is_file()
        else {}
    )
    # Default empty live overlay and prepare ordered record accumulator.
    overlay = om_overlay or {}
    records: dict[tuple[str, str, str], dict[str, object]] = {}

    def _add_row(
        schema: str,
        table: str,
        col_name: str,
        data_type: str,
        table_sens: str,
        table_ferpa: str,
        owner: str,
        explicit_desc: str,
    ) -> None:
        """Merge catalog, live OpenMetadata, and dbt metadata for one column row.

        Args:
            schema: Target schema name.
            table: Target table/model name.
            col_name: Column name.
            data_type: SQL/OpenMetadata column data type.
            table_sens: Table-level sensitivity classification.
            table_ferpa: Table-level FERPA tier.
            owner: Owning Domain Steward name.
            explicit_desc: Description defined in dbt ``schema.yml`` or ``manifest.json``.
        """
        # Normalize column name and look up static catalog tags/regimes.
        cname = col_name.lower()
        cat_entry = col_catalog.get(cname, {})
        raw_cat_tags = cat_entry.get("tags")
        cat_tags = [str(t) for t in raw_cat_tags] if isinstance(raw_cat_tags, list) else []
        # Extract static privacy regimes and live OpenMetadata column overlay.
        raw_regimes = cat_entry.get("regimes")
        cat_regimes = [str(r) for r in raw_regimes] if isinstance(raw_regimes, list) else []
        live = overlay.get((schema, table, cname))
        raw_live_tags = live.get("tags") if live else None
        # Merge catalog tags with live OpenMetadata tags while preserving order.
        live_tags = [str(t) for t in raw_live_tags] if isinstance(raw_live_tags, list) else []
        merged_tags = list(dict.fromkeys([*cat_tags, *live_tags]))

        # Column classification respects table perimeter while flagging any higher column tag on L3/L4 tables
        eff_sens = table_sens
        if table_sens in {"L3_Confidential", "L4_Restricted"}:
            # Escalate operational sensitivity if any column tag exceeds the table baseline.
            for t in merged_tags:
                if t.startswith("Sensitivity.") and SENSITIVITY_RANK.get(t.split(".", 1)[1], 0) > SENSITIVITY_RANK.get(eff_sens, 0):
                    eff_sens = t.split(".", 1)[1]
        eff_ferpa = table_ferpa
        # Escalate FERPA tier on T3/T4 tables when a column carries a stricter FERPA tag.
        if table_ferpa in {"T3_Directory_Info", "T4_FERPA_Record"}:
            # Promote FERPA tier if column-level tag ranks higher than table default.
            for t in merged_tags:
                if t.startswith("FERPA.") and FERPA_RANK.get(t.split(".", 1)[1], 0) > FERPA_RANK.get(eff_ferpa, 0):
                    eff_ferpa = t.split(".", 1)[1]

        # Derive statutory PII/RHI/PHI/TitleIV/FERPA booleans from effective regimes & tier.
        flags = _extract_privacy_flags(cat_regimes, eff_ferpa, eff_sens, cname)
        if eff_sens in {"L1_Public", "L2_Internal"}:
            # Certified L1/L2 BI models never expose row-level PII/RHI/PHI/TitleIV
            flags = {k: False for k in flags}

        # Prefer live OpenMetadata description -> dbt schema description -> catalog fallback.
        desc = (
            # Pick first non-empty description across live OM, dbt YAML, and static catalog.
            (str(live.get("description") or "").strip() if live else "")
            or explicit_desc.strip()
            or str(cat_entry.get("description") or "").strip()
            or f"Governed column {cname} on {schema}.{table}."
        )
        # Serialize pipe-delimited glossary term references when present in catalog metadata.
        raw_g_terms = cat_entry.get("glossary_terms")
        g_terms = "|".join(str(g) for g in raw_g_terms) if isinstance(raw_g_terms, list) else ""
        # Store normalized governance row keyed by `(schema, table, column)` to let manifest enrich schema.yml.
        records[(schema, table, cname)] = {
            # Identify column uniquely by `(table_schema, table_name, column_name)` and SQL type.
            "table_schema": schema,
            "table_name": table,
            "column_name": cname,
            "data_type": (str(live.get("data_type") or "") if live else "") or data_type or "VARCHAR",
            # Record effective sensitivity & FERPA strings plus numeric ranks for SQL max() gates.
            "sensitivity_level": eff_sens,
            "sensitivity_rank": SENSITIVITY_RANK.get(eff_sens, 3),
            "ferpa_tier": eff_ferpa,
            "ferpa_rank": FERPA_RANK.get(eff_ferpa, 4),
            # Serialize boolean flags as lowercase `"true"`/`"false"` strings for dbt seed CSV.
            "is_pii": "true" if flags["is_pii"] else "false",
            "is_rhi": "true" if flags["is_rhi"] else "false",
            # Serialize PHI, FERPA education record, and Title IV financial aid flags.
            "is_phi": "true" if flags["is_phi"] else "false",
            "is_ferpa_record": "true" if flags["is_ferpa_record"] else "false",
            "is_title_iv": "true" if flags["is_title_iv"] else "false",
            # Flatten newlines inside descriptions so CSV stays single-line per record.
            "glossary_terms": g_terms,
            "domain_owner": owner,
            # Collapse embedded newlines in description and record authoritative metadata source.
            "description": desc.replace("\n", " "),
            "source_authority": "openmetadata_api" if live else "governance_catalog",
        }

    # 1. Read schema.yml files first so all models exist even before dbt compile
    for default_schema, default_sens, yml_path in SCHEMA_FILE_DEFAULTS:
        if not yml_path.is_file():
            continue
        doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        # Iterate over each declared model entry in the layer `schema.yml`.
        for mod in doc.get("models", []) or []:
            mname = str(mod["name"])
            meta = mod.get("meta") or {}
            # Extract dbt `meta:` sensitivity/FERPA/owner or fall back to layer defaults.
            sens = str(meta.get("sensitivity_level") or default_sens)
            ferpa = str(meta.get("ferpa_tier") or ("T1_Non_FERPA" if sens == "L1_Public" else "T4_FERPA_Record"))
            owner = str(meta.get("domain_owner") or "IR_Director")
            for col in mod.get("columns", []) or []:
                # Register each documented column into `records` before manifest enrichment.
                _add_row(
                    # Target layer default schema, model name, column name, and SQL type.
                    default_schema,
                    mname,
                    str(col["name"]),
                    str(col.get("data_type") or "VARCHAR"),
                    # Supply resolved table-level sensitivity, FERPA tier, and owner.
                    sens,
                    ferpa,
                    # Supply resolved owner and compiled dbt column description.
                    owner,
                    str(col.get("description") or ""),
                )

    # 2. Enrich from compiled dbt manifest.json when available
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for node in manifest.get("nodes", {}).values():
            # Process only dbt models and snapshots (ignore tests/seeds/macros).
            if node.get("resource_type") not in {"model", "snapshot"}:
                continue
            # Use compiled schema/alias/meta from dbt's manifest to capture any overrides.
            schema = str(node.get("schema") or "main")
            tname = str(node.get("alias") or node["name"])
            meta = node.get("meta") or node.get("config", {}).get("meta", {}) or {}
            # Infer sensitivity/FERPA defaults by schema layer when dbt node meta omits them.
            sens = str(
                # Honor explicit dbt `meta.sensitivity_level`, otherwise infer from Medallion schema.
                meta.get("sensitivity_level")
                or ("L1_Public" if schema == "main_semantic" else ("L3_Confidential" if "silver" in schema or "quarantine" in schema else "L2_Internal"))
            )
            # Infer FERPA tier from resolved sensitivity when `meta.ferpa_tier` is absent.
            ferpa = str(meta.get("ferpa_tier") or ("T2_Deidentified_Suppressed" if sens in {"L1_Public", "L2_Internal"} else "T4_FERPA_Record"))
            owner = str(meta.get("domain_owner") or "IR_Director")
            # Emit governance rows for all columns compiled on the dbt model/snapshot node.
            for cname, cmeta in (node.get("columns") or {}).items():
                # Merge compiled dbt column definition on top of static `schema.yml` entry.
                _add_row(
                    # Target compiled schema, model/alias name, column name, and SQL type.
                    schema,
                    tname,
                    str(cname),
                    str(cmeta.get("data_type") or "VARCHAR"),
                    # Pass node-level defaults plus compiled column description.
                    sens,
                    ferpa,
                    owner,
                    str(cmeta.get("description") or ""),
                )

    # Emit deterministically sorted governance rows keyed by `(schema, table, column)`.
    return [records[k] for k in sorted(records)]


def write_column_governance_seed(
    out_path: Path = SEED_OUT_PATH,
    rows: list[dict[str, object]] | None = None,
) -> Path:
    """Write deterministic ``seed_column_governance.csv`` for dbt ``dim_column_governance``.

    Args:
        out_path: Destination CSV path (defaults to ``SEED_OUT_PATH``).
        rows: Optional pre-built governance rows; builds from catalog/manifest if ``None``.

    Returns:
        Path to the written CSV seed file.
    """
    final_rows = rows if rows is not None else build_column_governance_rows()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Use LF line endings (`lineterminator="\n"`) so git diffs stay clean across OSes.
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        # Write canonical CSV header followed by deterministically sorted column governance rows.
        writer = csv.DictWriter(fh, fieldnames=SEED_FIELDNAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(final_rows)
    return out_path


def compute_analysis_max_classification(
    rows: list[dict[str, object]],
    referenced: list[tuple[str, str] | tuple[str, str, str]],
) -> dict[str, object]:
    """Compute the QA high-water-mark classification for an analyst's referenced tables/columns.

    Args:
        rows: Column governance classification rows from ``build_column_governance_rows()``.
        referenced: Sequence of ``(schema, table)`` or ``(schema, table, column)``
            references extracted from an analyst query.

    Returns:
        Dictionary with max sensitivity/FERPA ranks, labels, and boolean privacy
        flags (``any_pii``, ``any_rhi``, ``any_phi``, ``any_ferpa_record``, ``any_title_iv``).
    """
    matched: list[dict[str, object]] = []
    # Collect all governance rows matching table-level or column-level query references.
    for ref in referenced:
        if len(ref) == 2:
            # 2-tuple `(schema, table)` expands to all governed columns in that table.
            sch, tbl = ref
            matched.extend(r for r in rows if r["table_schema"] == sch and r["table_name"] == tbl)
        else:
            # 3-tuple `(schema, table, col)` selects a single column classification row.
            sch, tbl, col = ref
            # Filter rows down to the single lowercase `column_name` match.
            matched.extend(
                r for r in rows if r["table_schema"] == sch and r["table_name"] == tbl and r["column_name"] == col.lower()
            )
    # Fail safe with `UNKNOWN` / rank 0 when none of the referenced columns exist in catalog.
    if not matched:
        # Assemble high-water-mark summary across matched sensitivity/FERPA/privacy columns.
        return {
            # Zero matched columns signals uncataloged/custom references needing review.
            "matched_columns": 0,
            "max_sensitivity_rank": 0,
            "max_sensitivity_level": "UNKNOWN",
            # Zero FERPA rank + all-False flags signal uncatalogued/custom references.
            "max_ferpa_rank": 0,
            "max_ferpa_tier": "UNKNOWN",
            "any_pii": False,
            # Default remaining privacy indicators to False on unmatched inputs.
            "any_rhi": False,
            "any_phi": False,
            "any_ferpa_record": False,
            "any_title_iv": False,
        }
    # Compute numeric high-water-mark across all matched columns (`max_s`, `max_f`).
    max_s = max(int(str(r["sensitivity_rank"])) for r in matched)
    max_f = max(int(str(r["ferpa_rank"])) for r in matched)
    # Assemble worst-case classification payload for downstream AI/export gating.
    return {
        "matched_columns": len(matched),
        "max_sensitivity_rank": max_s,
        "max_sensitivity_level": RANK_TO_SENSITIVITY.get(max_s, "L4_Restricted"),
        # Map numeric high-water ranks back to canonical sensitivity/FERPA tag strings.
        "max_ferpa_rank": max_f,
        "max_ferpa_tier": RANK_TO_FERPA.get(max_f, "T4_FERPA_Record"),
        "any_pii": any(str(r["is_pii"]).lower() == "true" for r in matched),
        "any_rhi": any(str(r["is_rhi"]).lower() == "true" for r in matched),
        # Aggregate boolean statutory flags with logical OR across all matched columns.
        "any_phi": any(str(r["is_phi"]).lower() == "true" for r in matched),
        "any_ferpa_record": any(str(r["is_ferpa_record"]).lower() == "true" for r in matched),
        "any_title_iv": any(str(r["is_title_iv"]).lower() == "true" for r in matched),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint writing ``seed_column_governance.csv`` with optional live OpenMetadata sync.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv``.

    Returns:
        Exit code ``0`` on success.
    """
    # Parse CLI flags for output seed path, live OpenMetadata overlay, and strictness.
    parser = argparse.ArgumentParser(description="Sync column governance classification seed from OpenMetadata/dbt.")
    parser.add_argument("--out", type=Path, default=SEED_OUT_PATH)
    parser.add_argument("--from-openmetadata", action="store_true")
    parser.add_argument("--strict", action="store_true", help="Fail if live OpenMetadata tag collection fails")
    # Parse CLI arguments against sys.argv or injected test list.
    args = parser.parse_args(argv)

    # Optionally overlay live OpenMetadata tags/descriptions when `--from-openmetadata` is passed.
    overlay: dict[tuple[str, str, str], dict[str, object]] = {}
    if args.from_openmetadata:
        from urllib.parse import urlparse

        # Normalize OpenMetadata host URL and refuse non-local plaintext HTTP.
        raw_om = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").strip().rstrip("/")
        parsed = urlparse(raw_om)
        host = (parsed.hostname or "").lower()
        # Reject plaintext HTTP outside loopback or `openmetadata-server` DNS.
        if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "openmetadata-server"}:
            raise ValueError(f"Refusing plaintext HTTP OpenMetadata URL for non-local host {host!r}.")
        # Append API v1 path prefix before authenticating.
        om_base = f"{raw_om}/api/v1"
        try:
            # Import `om_login` lazily so offline static builds work without OpenMetadata running.
            from load_openmetadata_governance import om_login

            # Authenticate and harvest live table/column tags as overlay metadata.
            hdrs = om_login()
            overlay = _collect_live_openmetadata_tags(om_base, hdrs)
        except (ImportError, requests.RequestException, TimeoutError, ValueError, RuntimeError) as exc:
            # Fail hard under `--strict` or production; otherwise degrade to static catalog.
            is_prod = os.getenv("EDUOSS_ENV", "demo").strip().lower() == "production"
            if args.strict or is_prod:
                print(f"[sync_column_governance] ERROR: OpenMetadata live sync failed: {exc}", file=sys.stderr)
                return 1
            # Warn and continue with static catalog in non-strict dev/demo runs.
            print(f"[sync_column_governance] WARN: OpenMetadata live sync unavailable ({exc}); using static catalog.", file=sys.stderr)
            # Gracefully fall back to static YAML + manifest if OpenMetadata is offline.
            overlay = {}

    # Build sorted governance rows, serialize CSV seed, and log row count + UTC timestamp.
    rows = build_column_governance_rows(om_overlay=overlay)
    out = write_column_governance_seed(out_path=args.out, rows=rows)
    print(f"Wrote {len(rows)} column governance classification rows -> {out} ({datetime.now(UTC).isoformat()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
