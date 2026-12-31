# 3-Year Institutional Data & Analytics Modernization Memo

- **To:** President, Provost, Chief Financial Officer, Chief Information Officer
- **From:** Executive Director of Institutional Research, Data & Analytics
- **Status:** Reference Decision Memo (Phase 7 — Assign Campus Owners, Budget Gates & Target Dates Before Adoption)
- **Standards Alignment:** SCUP Integrated Planning, EDUCAUSE/NACUBO Data Governance, OMB Circular A-94 (2023), GASB 96 (SBITAs), FERPA (34 CFR Part 99), GLBA Safeguards, ADA Title II / WCAG 2.1 AA

---

## 1. Executive Summary & Institutional Case

Campus decision-making is slowed by two structural bottlenecks: analytical queries hitting live transactional SIS replicas during registration and census windows, and shadow spreadsheets yielding conflicting headcounts across units. Sitting cleanly downstream of your existing campus ERP/SIS (PeopleSoft, Banner, Colleague, Workday, or Jenzabar), `edu-oss` provides an isolated dual-server open-source stack (`PostgreSQL 16 + PgBouncer` as a decoupled IR ODS mirror on Server 1; `MinIO + DuckDB + dbt Core` columnar OLAP lakehouse on Server 2), delivering a verified 30.8x analytical query speedup and 15.9x Zstd Parquet compression while preserving full open-table exit portability. Campuses can adopt it directly against an ERP reporting standby or in shadow mode against an existing on-prem reporting ODS alongside backfilled historical census snapshots.

Under OMB Circular A-94 (3.0% real discount rate), the platform avoids `$1,279,800` (50.4%) in 5-year undiscounted hard spend (`$1,174,820` Present Value; 26.1%–54.0% across stress-tested constant-dollar scenarios, and `$702,800` / 35.8% even when campus-wide BI and ITSM master contracts are already owned). It remains cash-flow positive from Year 1, avoids multi-year GASB 96 SBITA balance-sheet liability, and reclaims an estimated 1.2 FTE/year (non-additive) from manual statutory reconciliation to sustain a slim 6-FTE office without shadow IT (`5-Year-TCO-Model.md`, `Org-Chart-and-Central-IT-RACI.md`, `tco_calculator.py`).

## 2. Three-Year Integrated Roadmap (Priority → Budget → Governance)

- **Year 1 — Foundation, Workload Isolation & Top-Down Governance:** Stand up dual-server OLTP/OLAP separation, 10th-day frozen census snapshots (`snapshot_type = 'census'`, `snapshot_version`), Dagster overnight orchestration with failure alerts, OpenMetadata Business Glossary and independent Sensitivity (`L1–L4`) & FERPA (`T1–T4`) tagging, PostgreSQL/Superset RLS, and Central IT vs. IR RACI boundaries.
- **Year 2 — Accessible Self-Service BI, Intake SLAs & Statutory Automation:** Certify the `EduOSS Executive Command Center` in Apache Superset (WCAG 2.1 AA / Okabe-Ito palettes, `n < 10` suppression), deploy zero-egress local EduAI, launch Frappe Helpdesk 4-tier SLAs and Data Cookbook KB deflection, and automate IPEDS (EF/GR/DCS), NCES ACTS, State SLDS, and Common Data Set pipelines.
- **Year 3 — Integrated Planning, Accreditation & Continuous Assurance:** Operationalize 5-year SEM cohort-survival and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) planning, Evidence-as-Code accreditation matrices linked to institutional learning and budget cycles, and scheduled `make audit` plus quarterly privilege recertification.

## 3. Executive Decisions & Stage-Gate Authorizations Requested

| Decision / Gate | Accountable Owner(s) | Action Requested |
| :--- | :--- | :--- |
| 1. FY1 Infrastructure & IdP Perimeter | CIO, CFO | Authorize campus VPC VMs (`16 vCPU / 64 GiB RAM` across Server 1 & 2, or Center Node), one-time `$7k` `>=256GB` local AI node, `$3k/yr` WORM DR storage, and Campus IdP (OIDC/SAML + MFA) cutover. |
| 2. Dual-Control Census Restatement Policy | Provost, IR Director, Registrar | Mandate `P2` dual-control sign-off (`IR Director + Registrar/CFO`) for any `snapshot_version > 1` restatement after 10th-day census freeze. |
| 3. Data Governance & HECVAT 4 Gate | Executive Data Committee, CISO, GC | Ratify the FERPA/GLBA Charter and require HECVAT 4.1.6 + VPAT 2.5Rev / WCAG 2.1 AA scoring for all new vendor integrations (e.g., CRM). |
| 4. Slim 6-FTE Role & Upskilling Charter | Executive Director (IR), CFO | Adopt the 6-FTE operating model (ED/AD-led governance; BI split across Analysts & Engineers) with `$5k/yr` recurring industry-standard training. |
