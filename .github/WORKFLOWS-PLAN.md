# GitHub Actions Workflows (Planned for Phase 2)

Hosted under the `division-labs` GitHub organization as a public portfolio repository (leveraging unlimited free GitHub Actions minutes for open-source CI/CD).

This directory will house CI/CD automation introduced in **Phase 2 (`02-elt-and-orchestration/`)**:

- `dbt_ci.yml` — Triggered on Pull Requests touching SQL/dbt models:
  - Seeds a fast, deterministic CI fixture (`--scale ci`, ~1,000 students across 8 terms with all edge cases intact, `seed=42`) so CI finishes in under 60 seconds without generating the full 2M-row local benchmark dataset.
  - Runs `sqlfluff` linting (configured via root `.sqlfluff`) against SQL models.
  - Executes `dbt build` (models, snapshots, schema tests, and custom higher-ed singular tests including unified Phase 6 federal/CDS marts) against a local/CI DuckDB profile.
