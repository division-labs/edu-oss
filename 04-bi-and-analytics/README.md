# Phase 4: BI Architecture, Self-Service & AI Enablement

- **Tick-Tock Cadence:** Term 3 (`Tick` — Parallel-Run Signoff & `Tock` — Shadow Signoff)
- **Architectural & Operational Rationale:** Unchecked self-service BI leads to "dashboard sprawl" — dozens of departmental workbooks applying slightly different filter logic that obscure institutional trends. A 3-tier certification ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`), SQL-enforced small-cell suppression (`n < 10`), and a clear Data Literacy Guide give deans and faculty trustworthy self-service while ensuring conversational Text-to-SQL runs strictly against certified Gold views.

---

## Directory Layout

```text
04-bi-and-analytics/
├── README.md                              # This guide & deliverable checklist
├── Campus-Data-Literacy-Guide.md          # Guide on refresh cadence, census, RLS & suppression
├── ai_assistant/
│   ├── audit_ledger.py                    # Hash-chained SHA-256/SHA-384 audit ledger with flock & checkpoints
│   ├── cookbook_api.py                    # Modular Cookbook CMS HTTP handlers & cached module loader
│   ├── cookbook_audit_store.py            # SQLite WAL locks, per-section dates, audit & SOP cycle runs
│   ├── eduai_engine.py                    # Sensitivity-gated local Ollama Text-to-SQL engine
│   ├── portal_ui.py                       # Unified Platform Portal (/) & Where Are We Now calendar renderer
│   ├── sso_auth.py                        # Verified OIDC/MFA claims & demo SSO bridges (/sso/frappe, /sso/openmetadata, /sso/minio)
│   └── web_app.py                         # HTTP router for Portal (/), EduAI (/eduai/) & Cookbook API (/cookbook-api/*)
├── ml/
│   ├── ml_common.py                       # Shared PII guard, Fairlearn MetricFrame, ECE, MLflow, MinIO & plot helpers
│   ├── gateway_dfw_xgboost.py             # Course-level calibrated XGBoost + TreeSHAP + Fairlearn + MLflow pipeline
│   └── student_retention_lifecycle_xgboost.py # Individual-level life-cycle (adm->cen->mid->eot) XGBoost + Fairlearn + statsmodels pipeline
├── superset/
│   ├── __init__.py                        # Superset provisioning package marker
│   ├── superset_config.py                 # Okabe-Ito palette, Redis cache, DASHBOARD_RBAC & OIDC role sync
│   ├── duckdb_snapshots.py                # Read-only L1/L2 BI & L1-L3 Analyst DuckDB snapshot builders
│   ├── client.py                          # Authenticated Superset v1 REST API CRUD client
│   ├── dashboard_specs.py                 # Per-tab Certified dashboard chart builders, layout, native filters & SQL Lab queries
│   ├── rbac.py                            # EduOSS_* role permission filters, RLS policies & dev persona seeding
│   ├── bootstrap_superset.py              # Thin CLI entrypoint (--snapshot-only or full provisioning)
│   └── institutional_analytics_dashboard.json # Single-source-of-truth Certified dashboard, RBAC & RLS spec
└── tests/
    ├── conftest.py                        # Shared test helpers & canonical paths
    ├── test_cookbook_and_calendar.py      # Cookbook CMS, edit locks & planning/refresh calendars
    ├── test_eduai_guardrails.py           # EduAI sensitivity, AST allowlist, FIFO queue & Ollama
    ├── test_ml_gateway_dfw_pipeline.py    # XGBoost gateway DFW ML & fairness tests
    ├── test_multiuser_workspace_broker.py # Multi-user VSCodium & Tabularis broker tests
    ├── test_platform_hardening.py         # Compose hardening, CI permissions, secrets & DR
    ├── test_portal_and_sso.py             # Portal, Caddy routing, OIDC/MFA & SSO bridges
    └── test_superset_guardrails.py        # Superset perimeter, FERPA suppression & snapshots
```

---

## Deliverables Checklist

- [x] **Deploy Apache Superset + Redis (`superset/`):** Configured in `deploy/docker-compose.prod.yml` (`deploy/superset.Dockerfile`, Redis 7 + Apache Superset behind `/superset/`, provisioned via ephemeral `eduoss-bootstrap seed-superset`) and `superset/superset_config.py` (Redis cache, `PUBLIC_ROLE_LIKE = None`, `DASHBOARD_RBAC = True`, `FAB_ADD_SECURITY_API = True`) connecting exclusively to Server 2 `main_semantic` / `main_gold` datasets (strictly filtered to `L1_Public` and `L2_Internal` in `university_lakehouse_bi.duckdb`).
- [x] **Multi-Tab Certified Analytics (`superset/bootstrap_superset.py` & `institutional_analytics_dashboard.json`):** Provisioned **`edu-oss Institutional Analytics (Certified)`** across *Enrollment & Census*, *Retention & Equity Gaps*, *Course Bottlenecks & DFW*, *Net Tuition & Aid*, *Admissions & 6-Yr Grad*, and *Planning & Refresh* with Okabe-Ito colorblind-safe palette, `snapshot_type = 'census'` watermark, `headcount_by_student_campus` vs. `sch_by_class_campus`, native Term/Campus filters, and `suppression_status` / `cohort_n_suppressed` fields.
- [x] **Governed ML Pipeline (`ml/gateway_dfw_xgboost.py`):** Trains calibrated `XGBoost` `QuantileDMatrix` gateway DFW risk models over `L2` features with `TreeSHAP` model cards, Pell demographic-parity fairness auditing, S3 MinIO archival, and MLflow experiment tracking (`--profile ml`, `--static-prefix /mlflow`).
- [x] **EduAI Local Assistant & Cookbook Hybrid RAG (`ai_assistant/`):** Built sensitivity-gated local Ollama assistant (`:8502`) enforcing role-scoped RBAC/RLS (`provost_user`, `ir_analyst_user`, `dean_eng_user`), one-shot System-1 compliance and intent routing (`Auto | Data | Cookbook`), SQLite FTS5 + EmbeddingGemma hybrid Cookbook RAG (`cookbook_rag.py`) with layered hot-reloadable YAML prompt recipes (`prompt_recipes.yaml`, `prompt_registry.py`), post-execution `n < 10` suppression, zero-PII `query_id`-correlated thumbs feedback, quiet `platform_status.json` freshness footer on `/` and `/eduai/`, machine-readable statutory vault & dual-control restatement APIs, and guardrail-validated Frappe Helpdesk + Superset SQL Lab escalation.
- [x] **BI Guardrail & Accessibility Verification (`tests/test_superset_guardrails.py`, `tests/test_eduai_guardrails.py`):** Verified via `pytest` (`make test`) that `institutional_analytics_dashboard.json` and `bootstrap_superset.py` touch only `L1_Public`/`L2_Internal` `main_semantic` / `main_gold` datasets (never `raw_sis`, live `*_vw`, or `L4_Restricted` marts), enforce FERPA small-cell suppression, and enforce EduAI + Superset RLS rules.
- [x] **Visualization & Accessibility Standards (ADA Title II / WCAG 2.1 AA Target):** Implemented `okabeIto` colorblind-safe palette in `superset_config.py`, direct data labels (`show_value`, `key_value_percent`), descriptive chart captions, and paired WCAG summary tables.
- [x] **Automated BI-Level RBAC & RLS (`bootstrap_superset.py`):** Idempotently provisions `EduOSS_Provost` (`provost_user`, full university visibility) and `EduOSS_Dean_ENG` (`dean_eng_user`, `ENG`-scoped RLS, NTR excluded) directly via Superset's REST API.
- [x] **1-Page Campus Data Literacy Guide (`Campus-Data-Literacy-Guide.md`):** Published guide covering empirical overnight batch windows (`03:30 AM` Dagster refresh), 10th-day census freezes, `headcount_by_student_campus` vs. `sch_by_class_campus`, FERPA `n < 10` suppression, and RLS roles.

---

## Semantic Layer, Role-Playing Dimensions & Superset Filter Scoping

In Higher Ed institutional research (AIR / IPEDS / NACUBO / CEDS) and Kimball dimensional modeling, **role-playing dimensions** must keep distinct, role-qualified column names across dbt Gold/Semantic models, OpenMetadata governance (`03-data-governance/glossary/column_governance_catalog.yaml`), and EduAI Text-to-SQL:

- **Campus roles:** `student_campus_code` (student home/degree-granting campus driving headcount and net tuition) vs. `class_campus_code` (instructional delivery campus driving SCH workload and course DFW) vs. `campus_code` (institutional planning/event location).
- **Temporal / cohort grains:** `term_code` (active enrollment, section, or calendar term) vs. `cohort_term_code` (longitudinal FTFT entry cohort for 1-year retention and 6-year IPEDS GR) vs. `retention_term_code` (Fall-to-Fall measurement term) vs. `reporting_term_code` (CDS Fall reporting filing) vs. `academic_year` (annual NACUBO financial aid and net tuition cycle).
- **College roles:** `entry_college_code` (cohort-entry college for longitudinal retention) vs. `college_code` (course-offering college for section DFW).

Because Apache Superset native filters and cross-filters match across datasets strictly by literal column name, **`bootstrap_superset.py` does not flatten these domain columns**. Instead, the Certified dashboard scopes each native filter (`scope.rootPath`, `scope.excluded`, `chartsInScope`, `tabsInScope`) and cross-filter (`chart_configuration`) strictly to the tabs and charts whose datasets share that exact column and grain, and excludes fixed latest-census headline KPI cards from historical `Term Code` filters so users never encounter silent `rejected_filters` mismatches or empty KPI cards.

---

## Reference Resources & Stakeholder Alignment

- **Resources:** Apache Superset Security/RBAC/RLS/Redis Docs; EDUCAUSE (2024) *Horizon Action Plan: Unified Data Models & Top 10 IT Issues*.
- **Stakeholder Value (Provost, Deans & Faculty):** Delivers the `edu-oss Institutional Analytics (Certified)` dashboard and **EduAI** with SQL small-cell suppression (`n < 10`) paired with a 1-page Campus Data Literacy Guide.
