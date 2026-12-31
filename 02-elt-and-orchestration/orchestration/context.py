"""Shared runtime paths, sys.path bootstrap, DuckDB helpers, and Frappe client factory for Dagster orchestration."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import duckdb
from dagster_dbt import DbtProject
from dotenv import load_dotenv

load_dotenv()

ELT_ROOT = Path(__file__).resolve().parent.parent
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

REPO_ROOT = ELT_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_TICKETING_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)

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
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Query information_schema for all tables and views under main_gold.
        rows = con.execute(
            "SELECT LOWER(table_name) FROM information_schema.tables WHERE LOWER(table_schema) = 'main_gold';"
        ).fetchall()
        # Return normalized lowercase table names and always close connection.
        return {str(r[0]) for r in rows}
    finally:
        con.close()
