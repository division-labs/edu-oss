"""Thin CLI entrypoint orchestrating DuckDB BI/Analyst snapshots, Superset dashboards, and RBAC/RLS (#290)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(BI_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.runtime_env import origin_for_prefixed_url
from scripts.runtime_secrets import get_secret
from superset.client import SupersetClient
from superset.dashboard_specs import provision_certified_dashboard, register_certified_datasets
from superset.duckdb_snapshots import (
    build_analyst_duckdb_snapshot,
    build_bi_duckdb_snapshot,
    resolve_analyst_access_policy,
)
from superset.rbac import ensure_rls_personas

load_dotenv()

SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", SUPERSET_URL).rstrip("/")
SUPERSET_PUBLIC_ORIGIN = origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")
FRAPPE_PUBLIC_URL = os.getenv("FRAPPE_PUBLIC_URL", os.getenv("FRAPPE_URL", "http://127.0.0.1:8089")).rstrip("/")
FRAPPE_PUBLIC_ORIGIN = origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
OPENMETADATA_PUBLIC_URL = os.getenv(
    "OPENMETADATA_PUBLIC_URL", os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585")
).rstrip("/")
COOKBOOK_PUBLIC_URL = os.getenv(
    "COOKBOOK_PUBLIC_URL", os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080")
).rstrip("/")
SUPERSET_USER = os.getenv("SUPERSET_USER", "admin")
SUPERSET_PASSWORD = get_secret("SUPERSET_PASSWORD", "admin")


def main(argv: list[str] | None = None) -> None:
    """Refresh read-only BI/Analyst DuckDB snapshots and optionally provision Superset consoles."""
    parser = argparse.ArgumentParser(description="Bootstrap Apache Superset & DuckDB BI/Analyst snapshots.")
    parser.add_argument(
        "--snapshot-only",
        action="store_true",
        help="Refresh read-only DuckDB BI and Analyst snapshots without contacting Superset.",
    )
    args = parser.parse_args(argv)

    exported_bi_tables = set(build_bi_duckdb_snapshot())
    analyst_policy = resolve_analyst_access_policy()
    exported_analyst_tables = set(build_analyst_duckdb_snapshot(policy=analyst_policy))
    if args.snapshot_only:
        print(
            f"DuckDB snapshots refreshed: bi_tables={len(exported_bi_tables)}, "
            f"analyst_tables={len(exported_analyst_tables)}"
        )
        return

    client = SupersetClient(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD)
    db_id = client.ensure_database(
        "eduoss_duckdb_bi",
        "duckdb:////app/data/bi/university_lakehouse_bi.duckdb",
    )
    analyst_db_id: int | None = None
    if analyst_policy.get("enable_superset_analyst_db", True) and exported_analyst_tables:
        analyst_db_id = client.ensure_database(
            "eduoss_duckdb_analyst",
            "duckdb:////app/data/analyst/university_lakehouse_analyst.duckdb",
        )

    datasets, _ = register_certified_datasets(
        client,
        db_id,
        exported_bi_tables,
        analyst_db_id=analyst_db_id,
        exported_analyst_tables=exported_analyst_tables,
    )
    dash_id, all_chart_ids, saved_count = provision_certified_dashboard(
        client,
        db_id,
        datasets,
        superset_public_origin=SUPERSET_PUBLIC_ORIGIN,
        frappe_public_origin=FRAPPE_PUBLIC_ORIGIN,
        openmetadata_public_url=OPENMETADATA_PUBLIC_URL,
        cookbook_public_url=COOKBOOK_PUBLIC_URL,
    )
    rls_summary = ensure_rls_personas(client, datasets, dash_id=dash_id)
    print(
        f"Superset bootstrapped: db_id={db_id}, datasets={len(datasets)}, "
        f"charts={len(all_chart_ids)}, saved_queries={saved_count}, "
        f"dashboard_id={dash_id}, rls={rls_summary}"
    )


if __name__ == "__main__":
    main()
