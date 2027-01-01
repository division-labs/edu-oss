#!/usr/bin/env python3
"""Synchronize OpenMetadata & dbt column classifications into downstream QA reference tables (#119)."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import requests
from eduoss.core.clients import get_http_session
from eduoss.core.urls import resolve_internal_service_url

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.contracts.governance import (
    DEFAULT_SCHEMA_SPECS,
    load_classification_taxonomy,
    load_governance_manifest,
)

CATALOG_PATH = REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
DBT_ROOT = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
MANIFEST_PATH = DBT_ROOT / "target" / "manifest.json"
SEED_OUT_PATH = DBT_ROOT / "seeds" / "seed_column_governance.csv"

SCHEMA_FILE_DEFAULTS: tuple[tuple[str, str, Path], ...] = tuple(
    (schema, default_sens, DBT_ROOT / rel_yml) for schema, default_sens, _, rel_yml in DEFAULT_SCHEMA_SPECS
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
    """Derive column privacy regime flags from catalog regimes and table tier.

    Args:
        regimes: Declared privacy regime labels for the column.
        table_ferpa: Parent table FERPA tier tag.
        table_sens: Parent table sensitivity tier tag.
        col_name: Column name in lowercase or original case.

    Returns:
        Dictionary of boolean regime flags (``is_pii``, ``is_rhi``,
        ``is_phi``, ``is_ferpa_record``, ``is_title_iv``).
    """
    regime_set = {r.strip().lower() for r in regimes}
    lname = col_name.lower()
    # Flag direct PII, Racial/Health Information (RHI), PHI, Title IV aid, and FERPA records.
    is_pii = "pii" in regime_set or lname in {"ssn_hash", "legal_first_name", "legal_last_name", "preferred_name", "birth_date", "university_id"}
    is_rhi = "rhi" in regime_set or "rhi" in lname or lname == "aapor_disposition_code"
    is_phi = "phi" in regime_set or "phi" in lname
    is_title_iv = "title_iv" in regime_set or lname in {"sai_index", "offered_amount", "accepted_amount", "disbursed_amount", "cancelled_amount", "cost_of_attendance", "is_pell_eligible"}
    # Load taxonomy tiers to determine whether table sensitivity blocks BI use.
    tax = load_classification_taxonomy(repo_root=REPO_ROOT)
    bi_sens = tax.bi_allowed_sensitivity_tags()
    highest_priv = tax.highest_privacy_tag
    non_bi_sens = frozenset(t.tag for t in tax.sensitivity_levels if t.tag not in bi_sens)

    # Mark columns as FERPA records only when both privacy and sensitivity are elevated.
    is_ferpa_rec = table_ferpa == highest_priv and table_sens in non_bi_sens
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
    """Read live OpenMetadata table and column tags when the server is reachable.

    Args:
        om_base: Base OpenMetadata ``/api/v1`` URL.
        headers: Authenticated HTTP headers for OpenMetadata requests.

    Returns:
        Mapping of ``(schema, table, column)`` tuples to tag, description, and
        data type metadata dictionaries.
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
        resp = get_http_session().get(f"{om_base}/tables", headers=headers, params=params, timeout=15)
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

    Args:
        catalog_path: Path to ``column_governance_catalog.yaml``.
        manifest_path: Path to dbt ``target/manifest.json``.
        om_overlay: Optional live OpenMetadata column metadata overlay.

    Returns:
        Sorted list of column governance seed dictionaries.
    """
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        # Bind dbt project root and column catalog path for unified resolution.
        analytics_dir=DBT_ROOT,
        catalog_path=catalog_path,
    )
    # Default empty live overlay and prepare ordered record accumulator.
    overlay = om_overlay or {}
    records: dict[tuple[str, str, str], dict[str, object]] = {}

    # Load classification taxonomy tiers and axis prefixes for monotonic escalation.
    tax = load_classification_taxonomy(repo_root=REPO_ROOT)
    bi_sens = tax.bi_allowed_sensitivity_tags()
    non_bi_sens = frozenset(t.tag for t in tax.sensitivity_levels if t.tag not in bi_sens)
    # Derive OpenMetadata tag prefixes for sensitivity and privacy axes.
    sens_axis_prefix = f"{tax.sensitivity_axis_label}."
    priv_axis_prefix = f"{tax.privacy_axis_label}."
    elevated_priv = frozenset(t.tag for t in tax.privacy_tiers if t.level >= 3)

    # Iterate every cataloged dbt model and column to merge static and live tags.
    for mspec in gov.models.values():
        schema = mspec.schema
        table = mspec.name
        # Resolve column-level classification and descriptions for each table column.
        for cname, cspec in mspec.columns.items():
            # Combine catalog tags and live OpenMetadata tags while preserving order.
            live = overlay.get((schema, table, cname))
            raw_live_tags = live.get("tags") if live else None
            # Convert live OpenMetadata tag list to strings and deduplicate while preserving order.
            live_tags = [str(t) for t in raw_live_tags] if isinstance(raw_live_tags, list) else []
            merged_tags = list(dict.fromkeys([*cspec.tags, *live_tags]))

            # Escalate sensitivity monotonically on L3/L4 models if live tags raise the tier.
            eff_sens = cspec.sensitivity_level
            if mspec.sensitivity_level in non_bi_sens:
                for t in merged_tags:
                    # Compare live sensitivity tag ranks and retain the highest rank.
                    if t.startswith((sens_axis_prefix, "Sensitivity.")):
                        cand = t.split(".", 1)[1]
                        if tax.rank_sensitivity(cand) > tax.rank_sensitivity(eff_sens):
                            eff_sens = cand
            # Escalate FERPA tier monotonically when the parent model is elevated.
            eff_ferpa = cspec.ferpa_tier
            if mspec.ferpa_tier in elevated_priv:
                for t in merged_tags:
                    # Compare live privacy tag ranks and retain the highest tier.
                    if t.startswith((priv_axis_prefix, "FERPA.")):
                        cand = t.split(".", 1)[1]
                        if tax.rank_privacy(cand) > tax.rank_privacy(eff_ferpa):
                            eff_ferpa = cand

            # Derive regime booleans, clearing row-level flags on certified L1/L2 BI models.
            flags = _extract_privacy_flags(list(cspec.privacy_regimes), eff_ferpa, eff_sens, cname)
            if eff_sens in bi_sens:
                # Certified BI-allowed models never expose row-level PII/RHI/PHI/TitleIV
                flags = {k: False for k in flags}

            # Prefer live steward descriptions over catalog defaults and fallback prose.
            desc = (
                (str(live.get("description") or "").strip() if live else "")
                or cspec.description
                or f"Governed column {cname} on {schema}.{table}."
            )
            # Join linked business glossary terms into a pipe-delimited seed string.
            g_terms = "|".join(cspec.glossary_terms)
            # Emit normalized seed row with identity, classification ranks, and regime flags.
            records[(schema, table, cname)] = {
                # Bind table schema, table name, column name, and effective SQL data type.
                "table_schema": schema,
                "table_name": table,
                "column_name": cname,
                "data_type": (str(live.get("data_type") or "") if live else "") or cspec.data_type or "VARCHAR",
                # Record effective sensitivity and FERPA tier strings with numeric sort ranks.
                "sensitivity_level": eff_sens,
                "sensitivity_rank": tax.rank_sensitivity(eff_sens) or len(tax.sensitivity_levels),
                "ferpa_tier": eff_ferpa,
                "ferpa_rank": tax.rank_privacy(eff_ferpa) or len(tax.privacy_tiers),
                # Serialize PII, RHI, PHI, and FERPA-record booleans as lowercase strings.
                "is_pii": "true" if flags["is_pii"] else "false",
                "is_rhi": "true" if flags["is_rhi"] else "false",
                "is_phi": "true" if flags["is_phi"] else "false",
                "is_ferpa_record": "true" if flags["is_ferpa_record"] else "false",
                # Attach Title IV flag, glossary references, owner, and single-line description.
                "is_title_iv": "true" if flags["is_title_iv"] else "false",
                "glossary_terms": g_terms,
                "domain_owner": cspec.domain_owner,
                "description": desc.replace("\n", " "),
                # Record whether metadata came from live OpenMetadata or the static catalog.
                "source_authority": "openmetadata_api" if live else "governance_catalog",
            }

    # Emit deterministically sorted governance rows keyed by `(schema, table, column)`.
    return [records[k] for k in sorted(records)]


def write_column_governance_seed(
    out_path: Path = SEED_OUT_PATH,
    rows: list[dict[str, object]] | None = None,
) -> Path:
    """Write deterministic ``seed_column_governance.csv`` for ``dim_column_governance``.

    Args:
        out_path: Destination CSV seed file path.
        rows: Optional pre-computed governance rows; defaults to building rows.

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
    """Compute QA high-water-mark classification for referenced tables/columns.

    Args:
        rows: Column governance rows produced by ``build_column_governance_rows``.
        referenced: List of ``(schema, table)`` or ``(schema, table, column)`` tuples.

    Returns:
        Summary dictionary reporting matched column count, maximum sensitivity/FERPA
        ranks and labels, and aggregated privacy regime flags.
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
    # Compute worst-case sensitivity and FERPA ranks across all matched columns.
    tax = load_classification_taxonomy(repo_root=REPO_ROOT)
    max_s = max(int(str(r["sensitivity_rank"])) for r in matched)
    max_f = max(int(str(r["ferpa_rank"])) for r in matched)
    # Assemble worst-case classification payload for downstream AI/export gating.
    return {
        "matched_columns": len(matched),
        "max_sensitivity_rank": max_s,
        # Map maximum numeric ranks back to canonical taxonomy tags.
        "max_sensitivity_level": tax.tag_for_level("sensitivity", max_s),
        "max_ferpa_rank": max_f,
        "max_ferpa_tier": tax.tag_for_level("privacy", max_f),
        # Aggregate direct identity and survey privacy flags across matched columns.
        "any_pii": any(str(r["is_pii"]).lower() == "true" for r in matched),
        "any_rhi": any(str(r["is_rhi"]).lower() == "true" for r in matched),
        # Aggregate boolean statutory flags with logical OR across all matched columns.
        "any_phi": any(str(r["is_phi"]).lower() == "true" for r in matched),
        "any_ferpa_record": any(str(r["is_ferpa_record"]).lower() == "true" for r in matched),
        "any_title_iv": any(str(r["is_title_iv"]).lower() == "true" for r in matched),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint synchronizing OpenMetadata/dbt governance into seed CSV.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv``.

    Returns:
        Exit status code (``0`` on success, ``1`` on strict live sync failure).
    """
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
        raw_om = resolve_internal_service_url("openmetadata")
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
