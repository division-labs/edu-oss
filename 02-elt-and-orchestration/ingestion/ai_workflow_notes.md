# AI-Assisted Ingestion Workflow Notes

> Document during Phase 2 (Weeks 6–7): How local AI models via Ollama (model-agnostic; configured by default with `gemma4:26b`) were used in a low-cost local workflow to scaffold the `dlt` Canvas LMS nested JSON normalizer, schema-drift handlers, and unit tests — and how every generated artifact was audited for production rigor.

## 1. Local Model & Prompts Summary

- **Local Runtime / Model:** Ollama (any local model; configured by default with `gemma4:26b`)
- **Scaffolding Prompts:** Generated initial `dlt` resource skeletons for Canvas LMS REST v1 (`/courses`, `/enrollments`), Technolutions Slate Query Web Service, and NSC StudentTracker 3.0 using synthetic payload schemas (metadata-only; zero student PII in prompts).

## 2. Human Audit & Production Hardening

- Schema evolution / unexpected field checks: Verified `dlt` `schema_contract="freeze"` / `"evolve"` boundaries and added explicit `COALESCE` + `VARCHAR` casting in `staging/*.sql`.
- Idempotency & cursor watermark verification: Confirmed deterministic row counts across repeated `dlt_sis_bronze.py` and `dlt_external_sources.py` runs (and defined `SOURCE_MODE=campus` incremental watermark targets in `ROADMAP.md`).
- Unit test coverage added after audit: Enforced `make dbt-build` schema, contract, and singular SQL gates (`assert_no_orphan_aid`, `assert_census_control_reconciliation`, and `assert_100pct_program_plan_crosswalk_coverage`).
