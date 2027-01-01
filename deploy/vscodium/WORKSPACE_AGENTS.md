# AGENTS.md: EduOSS Workspace (`/home/eduoss/workspace`)

Instructions for coding agents working in `/home/eduoss/workspace`.

## Paths
- `projects/` (rw): SQL recipes (`sql/`), notebooks (`notebooks/`), offline RAG plugins (`algorithms/`).
- `exports/` (rw): Zstd Parquet and model-card outputs (`/home/eduoss/workspace/exports`).
- `scratch/` (rw): Persistent scratch Git workspace.
- `statutory_reporting/` (ro): Reference federal/state reporting scripts.
- Single-user Compose may also mount `ml/` (rw), `university_analytics/` (ro), and `ai_prompts/` (ro).
- Multi-user workspaces may also mount `offices/<office_id>/`.

## Rules
- Read-only sources: Never write back to campus ERPs or mutate Bronze, Silver, Gold, or L4 tables.
- Authorized row-level reads: analysts, engineers, and admins may query individual or pseudonymized rows permitted by RBAC/RLS. Do not add aggregate small-cell suppression (`n < 10`) unless authoring a public or external aggregate report.
- Engines: query DuckDB read-only via `DUCKDB_PATH` (`/app/data/bi/university_lakehouse_bi.duckdb`), or PostgreSQL ODS via `PGBOUNCER_HOST`, `PGBOUNCER_PORT`, and `PGBOUNCER_ROLE`.
- Exports: write Parquet via `COPY (SELECT ...) TO '/home/eduoss/workspace/exports/<name>.parquet' (FORMAT PARQUET, COMPRESSION ZSTD)`. If using CTEs (`WITH`), place `WITH` inside `COPY (...)` rather than before `COPY`.
- Grounding: inspect files under `/home/eduoss/workspace` before citing schemas or paths. Do not assume `eduoss` source modules are mounted or importable.
- Python: use `from __future__ import annotations`, explicit type hints, and Pydantic v2 models for config or structured payloads. Never hardcode secrets, hostnames, or raw PII.
- SQL: use lowercase DuckDB SQL (`<= 120` chars in `projects/`, `<= 100` chars in dbt models).

## Verify
- Python lint: `ruff check <path>`
- SQL lint (standalone analyst SQL): `sqlfluff lint --templater raw <path>`
- Python tests (when applicable): `pytest -q <test_path>`
