# `edu-oss` Engineering Principles & Shared Architecture

Follow `abstract · modular · consistent · adaptable` across every change:

1. **Single Sources of Truth (Reuse Before Adding):**
   - Secrets & PG/MinIO clients: `scripts/runtime_secrets.py` (`get_secret`, never raw `*_PASSWORD` env fallbacks).
   - Runtime paths & URLs: `scripts/runtime_env.py` (`origin_for_prefixed_url`, `resolve_duckdb_path`, `resolve_blueprint_path`).
   - Governance & PII tiers: `scripts/governance_manifest.py` (`GovernanceManifest`, `BASELINE_DIRECT_PII_COLUMNS`).
   - Bronze contracts & typed shims: `contracts/canonical_entities.yaml` + `02-elt-and-orchestration/ingestion/contract_registry.py`.
   - Design tokens: `scripts/brand_tokens.py` (`render_brand_css_vars`).
2. **Database & Tier Independence:**
   - Keep `INGESTION_TARGET=lakehouse` 100% functional with zero PostgreSQL requirements (`postgres_ods` is optional).
   - Keep Tier 1 and Tier 2 `dbt build` runs independent of Tier 3 and optional external sources (`sis_source` / `external_source`).
3. **Calendar, Multi-UNITID & UX Consistency:**
   - Avoid hardcoded `%3` fallbacks, raw `term_seq` arithmetic, `SEMESTER`-only joins, single-`UNITID` assumptions, or hardcoded `20253`/`ENG`/`CAMP_ONL` literals in new models and services.
   - Keep `Makefile` lean (parameterize existing targets instead of adding redundant top-level commands) and preserve existing console tab-launch, cycle-run, and metadata plumbing behavior.
4. **Official Docs & Verification First:**
   - Verify framework and vendor behavior against official docs (`dbt`, `dlt`, `DuckDB`, `sqlglot`, vendor APIs) rather than guessing.
   - Keep code, docstrings, comments, and instructions decoupled from tracker issue numbers.
   - Use short-lived branches off `main` with PRs and run `make lint`, `make test`, `make iac CHECK=1`, and `dbt build` before merge.
5. **Modular Tests, Real Simulation & Release Gates:**
   - Keep unit and Playwright E2E test suites split into domain-scoped modules, extracting shared helpers cleanly rather than growing monolithic test files.
   - Design tests to mimic actual end-to-end operator and user workflows (real CLI command sequences, multi-step Playwright UI clicks/saves/reloads via `scripts/verify_portal_e2e.py`, and live Mailpit SMTP-to-ticket/alert roundtrips via `scripts/verify_diamond_e2e.py`) rather than isolated mock-only checks.
   - Tag milestone release candidates as `vX.Y.0-rc.N` (`Pre-release`) and official milestone releases as `vX.Y.0` (`Latest`) via `.github/workflows/release.yml` and `.github/workflows/ghcr_images.yml`.
