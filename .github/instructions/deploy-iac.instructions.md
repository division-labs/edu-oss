---
applyTo: "deploy/**,.github/workflows/**"
---

# Deploy, IaC & GitHub Workflow Guidelines

- **Least-Privilege Workflow Tokens:** Every workflow and job must declare explicit `permissions` with `contents: read` by default. Scope write permissions (`packages: write`, `contents: write`) strictly to the exact publishing job that needs them and never grant `write-all`.
- **Pinned Actions & Hardened Containers:** Pin third-party GitHub Actions to full commit SHAs and validate container security posture with `python scripts/check_container_hardening.py`.
- **IaC Parity:** Whenever `deploy/provision.campus.example.json` or IaC templates change, regenerate and verify parity via `make iac CHECK=1` (`scripts/render_provision_iac.py --check`).
- **Database Portability & Single-Writer Safety:** Keep `INGESTION_TARGET=lakehouse` completely functional without requiring a local Postgres ODS container, preserve `QueuedRunCoordinator` (`duckdb_writer: 1`) serialization in `02-elt-and-orchestration/orchestration/dagster.yaml`, and keep `STORAGE_VERSION 'v1.4.0'` on read-only DuckDB serving snapshots.
- **Volume Upgrade Safety:** Stamp baked build artifacts (such as `dbt_target`) in `deploy/Dockerfile` and refresh stale named volumes cleanly in `deploy/entrypoint.sh`.
