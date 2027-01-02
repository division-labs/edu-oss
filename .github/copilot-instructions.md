# `edu-oss` Engineering Principles & Shared Architecture

## Core Design Principle
Apply an **abstract, modular, consistent, and adaptable** engineering standard across every change:
- **Abstract:** Hide institutional variation (academic calendars, ERP schemas, UNITIDs, storage backends, IdPs) behind clean contracts and protocols rather than hardcoded lists or counts.
- **Modular:** Keep boundaries decoupled in deep modules and swappable ports so subsystems can be tested, replaced, or scaled independently.
- **Consistent:** Route cross-cutting concerns through canonical single sources of truth (Pydantic v2 contracts, shared URL/secret/authz helpers, shared UI tokens, uniform CLI patterns).
- **Adaptable:** Design schemas, policies, and deployments to flex cleanly across campus sizes, calendars, and airgapped or cloud environments without rewrites.

Keep this principle internal to architecture and code decisions: never reference or name-drop "abstract, modular, consistent, adaptable" or "design philosophy" boilerplate in GitHub issues, comments, PR descriptions, code comments, or documentation. Describe the concrete technical boundaries and mechanisms directly instead.

## Pre-Implementation Self-Check (Run Before Coding)
1. **Read Full Context First:** Read the target GitHub issue body AND all comments (`gh issue view <num> --comments`) before coding so prior harmonization and UX notes are never missed.
2. **Variation Points:** Identify what can grow or vary (table counts, academic calendars, ERP schemas, UNITIDs, DB backends) and hide it behind dynamic discovery or declarative contracts rather than hardcoded lists or counts.
3. **Deep Modules First:** Before adding a parser, config loader, or helper, check whether an existing canonical module should own it instead.
4. **Workflow-First Tests:** Test real end-to-end operator and user workflows in domain-scoped test modules, asserting behavioral invariants rather than internal counts or isolated mocks.
5. **Small Verified Slices:** Ship one cohesive vertical slice per short-lived branch and PR off `main`, keeping `make lint`, `make test`, `make iac CHECK=1`, and `dbt build` green before merge.

## Post-PR Consistency & Pydantic Audit (Run After Each PR)
1. **Cross-Codebase Pattern & Anti-Pattern Audit:** After each PR, re-check whether new abstractions, helpers, URL/env resolvers, or CLI/API patterns apply more broadly across sibling modules without clobbering existing working behavior or `ui_managed` state, and eliminate emerging anti-patterns (duplicated helpers, brittle inline shells, raw untyped dicts, or hidden globals).
2. **Pydantic v2 Config & Composability:** Use Pydantic v2 contracts and JSON Schema parity wherever higher-education institutional configurability, composability, or end-user UX boundaries create a practical need, keeping minimal runtime helpers (`eduoss/core/env.py`, `eduoss/core/urls.py`, `eduoss/core/brand_tokens.py`, `eduoss/core/http_security.py`, `eduoss/core/logging.py`) stdlib-only.
3. **Milestone Harmonization:** Keep related GitHub issue bodies and comments aligned with the latest architectural decisions.

## Shared Single Sources of Truth
- Secrets and PG/MinIO clients: `eduoss/core/secrets.py` (`get_secret`, never raw `*_PASSWORD` env fallbacks).
- Runtime paths and URLs: `eduoss/core/env.py` (`origin_for_prefixed_url`, `resolve_duckdb_path`, `resolve_blueprint_path`).
- SQLite WAL stores, online backup, and store registry: `eduoss/core/sqlite.py` (`open_sqlite`, `register_sqlite_store`, `registered_sqlite_stores`, `checkpoint_sqlite`, `backup_sqlite_online`).
- Pooled HTTP clients, PKI/egress session guard, and DuckDB access: `eduoss/core/clients.py` (`create_http_session`, `get_http_session`, `connect_duckdb`, `open_duckdb`, `resolve_analytics_duckdb_path`, `login_superset`, `login_openmetadata`).
- API, manifest, export, and workspace contracts: `eduoss/contracts/api.py` (Pydantic v2 models).
- Composable RBAC, dynamic RLS, and dual-mode custody: `eduoss/authz/store.py` + `eduoss/authz/pdp.py` + `eduoss/authz/rls.py` (`ui_managed` default + optional `gitops_locked`).
- Governance, PII tiers, quarantine discovery, and SQL steward routing: `eduoss/contracts/governance.py` (`GovernanceManifest`, `ClassificationTaxonomy`, `discover_quarantine_tables`, `resolve_owner_for_sql`, `BASELINE_DIRECT_PII_COLUMNS`).
- Bronze contracts and typed tier shims: `contracts/canonical_entities.yaml` + `02-elt-and-orchestration/ingestion/contract_registry.py`.
- Reconciliation specs and parity checks: `contracts/reconciliation_specs.yaml` + `eduoss/governance/reconcile.py`.
- Statutory vault, Portal health, and campus clock: `eduoss/governance/statutory_vault.py` (`evaluate_platform_health`, `format_portal_refresh_line`, `format_campus_clock`).
- Statutory retention and defensible disposition: `eduoss/governance/retention.py` + `deploy/retention_policy.json` (Zero-PII certificates, Legal Holds).
- Design tokens and shared UI shells: `eduoss/core/brand_tokens.py` (`render_brand_css_vars`, `render_workspace_shell_css`, `render_health_dot_css`).
- Service URL, internal endpoint defaults, and ingress routing: `eduoss/core/urls.py` (`resolve_service_url`, `resolve_internal_service_url`, `SERVICE_ROUTES`).

## Repository Invariants
- **Core vs. Swappable Ports:** Keep canonical contracts, dbt Silver/Gold SQL, and governance/audit policies in the stable core, and keep the seven institutional ports strictly swappable behind thin contracts: upstream/external collectors, ODS/storage (`postgres_ods` default, `lakehouse` zero-Postgres alternate, or campus SQL Server/Oracle/Snowflake ODS + S3), OIDC IdPs, BI consumers, ITSM/alert sinks, optional local AI inference, and `EDUOSS_BLUEPRINT_DIR`/IaC deployment overlays.
- **Zero-Egress & Tier Independence:** Keep Tier 1/2 `dbt build` and zero-egress/airgapped deployments 100% functional with Tier-3 sources, external public API collectors, local AI, and optional profiles (`ml`, `ide`) disabled or swapped.
- **Single-Writer & Dual-Mode State Custody:** Never write back to campus ERPs, keep Dagster as the sole DuckDB writer publishing atomic `:ro` BI/Analyst snapshots, and preserve `ui_managed` console state across upgrades (never clobbering live UI edits, with Git export and optional `gitops_locked`).
- **Official Docs & Clean Hygiene:** Verify framework and vendor behavior against official docs (`dbt`, `dlt`, `DuckDB`, `sqlglot`, vendor APIs) rather than guessing. Keep code, tests, docstrings, comments, and instructions decoupled from tracker issue numbers, and never repeat design-philosophy slogans (`abstract · modular · consistent · adaptable`) in GitHub issues, comments, PRs, code, or docs.
- **Lean CLI & UX Continuity:** Parameterize existing `Makefile` targets instead of adding redundant top-level commands, and preserve existing console tab-launch, cycle-run, and metadata plumbing behavior.
- **Release Cadence:** Tag milestone release candidates as `vX.Y.0-rc.N` (`Pre-release`) and official milestone releases as `vX.Y.0` (`Latest`) via `.github/workflows/release.yml` and `.github/workflows/ghcr_images.yml`, keeping default `EDUOSS_IMAGE_TAG` synchronized with `release.yml` and regenerating the active release tag when post-release fixes merge.
- **Domain-Scoped Instructions:** Follow `.github/instructions/*.instructions.md` when editing dbt SQL/macros, UI consoles, test suites, or `deploy/` and CI workflows.
