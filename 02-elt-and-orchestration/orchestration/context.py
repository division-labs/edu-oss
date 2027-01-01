"""Shared runtime paths, sys.path bootstrap, DuckDB helpers, and Frappe client factory for Dagster orchestration."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dagster_dbt import DbtProject
from dotenv import load_dotenv

load_dotenv()

ELT_ROOT = Path(__file__).resolve().parent.parent
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

REPO_ROOT = ELT_ROOT.parent
for _extra_dir in (
    REPO_ROOT,
    REPO_ROOT / "03-data-governance" / "scripts",
    REPO_ROOT / "04-bi-and-analytics" / "ml",
    REPO_ROOT / "05-service-delivery-and-pm" / "ticketing",
    REPO_ROOT / "06-federal-reporting-accreditation-plan",
):
    _extra_s = str(_extra_dir)
    if _extra_s not in sys.path:
        sys.path.insert(0, _extra_s)

from eduoss.core.clients import connect_duckdb
from frappe_client import SharedFrappeClient

DBT_PROJECT_DIR = ELT_ROOT / "university_analytics"
dbt_project = DbtProject(project_dir=DBT_PROJECT_DIR)
EDUOSS_TIMEZONE = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"

_VENV_DBT = REPO_ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("dbt.exe" if os.name == "nt" else "dbt")
DBT_EXECUTABLE = str(_VENV_DBT) if _VENV_DBT.exists() else "dbt"


def _open_frappe_client(base_url: str, *, timeout: int = 10) -> SharedFrappeClient:
    """Create an authenticated `SharedFrappeClient` bound to `base_url`."""
    return SharedFrappeClient(base_url, timeout=timeout)


def _duckdb_path() -> Path:
    """Resolve the active DuckDB lakehouse path from `DUCKDB_PATH`."""
    raw = Path(os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb"))
    return raw if raw.is_absolute() else (REPO_ROOT / raw).resolve()


def _existing_gold_tables(duckdb_path: Path) -> set[str]:
    """Return lowercase materialized table/view names present in ``main_gold``.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database file.

    Returns:
        Set of lowercase table or view names in the ``main_gold`` schema.
    """
    # Return empty when the DuckDB file has not been materialized yet.
    if not duckdb_path.exists():
        return set()
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Query information_schema for all tables and views under main_gold.
        rows = con.execute(
            "SELECT LOWER(table_name) FROM information_schema.tables WHERE LOWER(table_schema) = 'main_gold';"
        ).fetchall()
        # Return normalized lowercase table names and always close connection.
        return {str(r[0]) for r in rows}
    finally:
        con.close()
