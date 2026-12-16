# Phase 4: BI Architecture, Self-Service & AI Enablement

- **Timeline:** Weeks 16–18
- **Phase Milestone:** `phase-4-bi-superset`
- **Architectural & Operational Rationale:** Unchecked self-service BI leads to "dashboard sprawl" — dozens of departmental workbooks applying slightly different filter logic that obscure institutional trends. A 3-tier certification ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`), SQL-enforced small-cell suppression (`n < 10`), and a clear Data Literacy Guide give deans and faculty trustworthy self-service while ensuring conversational Text-to-SQL runs strictly against certified Gold views.

---

## Directory Layout

```text
04-bi-and-analytics/
├── README.md                              # This guide & deliverable checklist
├── Campus-Data-Literacy-Guide.md          # Guide on refresh cadence, census, RLS & suppression
├── ai_assistant/
│   ├── eduai_engine.py                    # Sensitivity-gated local Ollama Text-to-SQL engine
│   └── web_app.py                         # EduAI (:8502) web UI with RBAC, ledger & Frappe/Superset escalation
├── superset/
│   ├── docker-compose.superset.yml        # Superset + Redis cache overlay (--profile bi)
│   ├── superset_config.py                 # Okabe-Ito palette, Redis cache & DASHBOARD_RBAC
│   ├── bootstrap_superset.py              # Provisions 5-tab dashboard, 14 charts, RLS & SQL Lab
│   └── institutional_analytics_dashboard.json # Declarative Certified dashboard JSON spec
└── tests/
    └── test_bi_semantic_guardrails.py     # BI, FERPA suppression & EduAI guardrail tests
```

---

## Deliverables Checklist

- [x] **Deploy Apache Superset + Redis (`superset/`):** Configured `superset/docker-compose.superset.yml` (`--profile bi`, Redis 7 + Apache Superset 4.1.1) and `superset/superset_config.py` (Redis cache, `PUBLIC_ROLE_LIKE = None`, `DASHBOARD_RBAC = True`) connecting exclusively to Server 2 `main_semantic` / `main_gold` datasets.
- [x] **5-Tab Certified Analytics (`superset/bootstrap_superset.py` & `institutional_analytics_dashboard.json`):** Provisioned **`edu-oss Institutional Analytics (Certified)`** across **5 tabs / 14 charts** (*Enrollment & Census*, *Retention & Equity Gaps*, *Course Bottlenecks & DFW*, *Net Tuition & Aid*, *Admissions & 6-Yr Grad*) with Okabe-Ito colorblind-safe palette, `snapshot_type = 'census'` watermark, `headcount_by_student_campus` vs. `sch_by_class_campus`, native Term/Campus filters, and `suppression_status` / `cohort_n_suppressed` fields.
- [x] **EduAI Local Assistant (`ai_assistant/`):** Built sensitivity-gated local Ollama assistant (`:8502`) enforcing 4-role RBAC/RLS (`provost_user`, `ir_analyst_user`, `dean_eng_user`, `dean_arts_user`), post-execution `n < 10` suppression, thread-safe role-scoped history + append-only audit log, and one-click Frappe Helpdesk + Superset SQL Lab escalation.
- [x] **BI Guardrail & Accessibility Verification (`tests/test_bi_semantic_guardrails.py`):** Verified via `pytest` (`make test`) that the dashboard spec queries only `main_semantic` / `main_gold` (never `raw_sis` or live `*_vw`), enforces FERPA small-cell suppression, and enforces EduAI + Superset RLS rules.
- [x] **Visualization & Accessibility Standards (ADA Title II / WCAG 2.1 AA Target):** Implemented `okabeIto` colorblind-safe palette in `superset_config.py`, direct data labels (`show_value`, `key_value_percent`), descriptive chart captions, and paired WCAG summary tables.
- [x] **BI-Level RBAC, RLS & Lifecycle Governance (`docs/screenshots/`):** Configured `provost_user` (`EduOSS_Provost`, full university visibility) and `dean_eng_user` (`EduOSS_Dean_ENG`, locked via Superset RLS to `entry_college_code = 'ENG'` / `college_code = 'ENG'`) and verified live API isolation (`10` vs. `2` rows).
- [x] **1-Page Campus Data Literacy Guide (`Campus-Data-Literacy-Guide.md`):** Published guide covering empirical overnight batch windows (`03:30 AM` Dagster refresh), 10th-day census freezes, `headcount_by_student_campus` vs. `sch_by_class_campus`, FERPA `n < 10` suppression, and RLS roles.

---

## Reference Resources & Stakeholder Alignment

- **Resources:** Apache Superset Security/RBAC/RLS/Redis Docs; EDUCAUSE (2024) *Horizon Action Plan: Unified Data Models & Top 10 IT Issues*.
- **Stakeholder Value (Provost, Deans & Faculty):** Delivers the 5-tab `edu-oss Institutional Analytics (Certified)` dashboard and **EduAI** with SQL small-cell suppression (`n < 10`) paired with a 1-page Campus Data Literacy Guide.
