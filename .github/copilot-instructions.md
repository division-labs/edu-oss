# `edu-oss` Engineering Principles & Shared Architecture

Follow `abstract · modular · consistent · adaptable` across every change.

## Pre-Implementation Self-Check (Run Before Coding)
1. **Read Full Context First:** Read the target GitHub issue body AND all comments (`gh issue view <num> --comments`) before coding so prior harmonization and UX notes are never missed.
2. **Variation Points:** Identify what can grow or vary (table counts, academic calendars, ERP schemas, UNITIDs, DB backends) and hide it behind dynamic discovery or declarative contracts rather than hardcoded lists or counts.
3. **Deep Modules First:** Before adding a parser, config loader, or helper, check whether an existing canonical module should own it instead.
4. **Workflow-First Tests:** Test real end-to-end operator and user workflows in domain-scoped test modules, asserting behavioral invariants rather than internal counts or isolated mocks.
5. **Small Verified Slices:** Ship one cohesive vertical slice per short-lived branch and PR off `main`, keeping `make lint`, `make test`, `make iac CHECK=1`, and `dbt build` green before merge.

## Shared Single Sources of Truth
- Secrets and PG/MinIO clients: `scripts/runtime_secrets.py` (`get_secret`, never raw `*_PASSWORD` env fallbacks).
- Runtime paths and URLs: `scripts/runtime_env.py` (`origin_for_prefixed_url`, `resolve_duckdb_path`, `resolve_blueprint_path`).
- API, manifest, export, and workspace contracts: `scripts/api_contracts.py` (Pydantic v2 models).
- Composable RBAC and dual-mode custody: `scripts/rbac_store.py` + `scripts/authz_pdp.py` (`ui_managed` default + optional `gitops_locked`).
- Governance, PII tiers, and model PKs: `scripts/governance_manifest.py` (`GovernanceManifest`, `BASELINE_DIRECT_PII_COLUMNS`).
- Bronze contracts and typed tier shims: `contracts/canonical_entities.yaml` + `02-elt-and-orchestration/ingestion/contract_registry.py`.
- Reconciliation specs and parity checks: `contracts/reconciliation_specs.yaml` + `scripts/reconcile_engine.py`.
- Statutory vault, Portal health, and campus clock: `scripts/statutory_vault.py` (`evaluate_platform_health`, `format_portal_refresh_line`, `format_campus_clock`).
- Statutory retention and defensible disposition: `scripts/retention_engine.py` + `deploy/retention_policy.json` (Zero-PII certificates, Legal Holds).
- Design tokens and shared UI shells: `scripts/brand_tokens.py` (`resolve_service_url`, `render_brand_css_vars`, `render_workspace_shell_css`, `render_health_dot_css`).

## Repository Invariants
- **Database & Tier Independence:** Keep `INGESTION_TARGET=lakehouse` 100% functional with zero PostgreSQL requirements (`postgres_ods` is optional), and keep Tier 1/2 `dbt build` runs independent of Tier 3 and optional external sources.
- **Official Docs & Clean Hygiene:** Verify framework and vendor behavior against official docs (`dbt`, `dlt`, `DuckDB`, `sqlglot`, vendor APIs) rather than guessing. Keep code, tests, docstrings, comments, and instructions decoupled from tracker issue numbers.
- **Lean CLI & UX Continuity:** Parameterize existing `Makefile` targets instead of adding redundant top-level commands, and preserve existing console tab-launch, cycle-run, and metadata plumbing behavior.
- **Release Cadence:** Tag milestone release candidates as `vX.Y.0-rc.N` (`Pre-release`) and official milestone releases as `vX.Y.0` (`Latest`) via `.github/workflows/release.yml` and `.github/workflows/ghcr_images.yml`.
- **Domain-Scoped Instructions:** Follow `.github/instructions/*.instructions.md` when editing dbt SQL/macros, test suites, or `deploy/` and CI workflows.
