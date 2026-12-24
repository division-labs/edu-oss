# 3-Year Institutional Data & Analytics Modernization Memo

- **To:** President, Provost, Chief Financial Officer, Chief Information Officer
- **From:** Executive Director of Institutional Research, Data & Analytics
- **Status:** Reference Decision Memo (Phase 7 — Assign Campus Owners, Budget Gates & Target Dates Before Adoption)
- **Standards Alignment:** SCUP Integrated Planning, EDUCAUSE/NACUBO Data Governance, OMB Circular A-94 (2023), GASB 96 (SBITAs), FERPA (34 CFR Part 99), GLBA Safeguards, ADA Title II / WCAG 2.1 AA

---

## 1. Executive Summary & Institutional Case

Campus decision-making is slowed by two structural bottlenecks: analytical queries hitting live transactional SIS replicas during registration/census windows, and shadow spreadsheets yielding conflicting headcounts across units. **edu-oss** replaces this pattern with an isolated dual-server open-source lakehouse (`PostgreSQL 16 + PgBouncer` OLTP on Server 1; `MinIO + DuckDB + dbt Core` OLAP on Server 2), delivering a verified **30.8x analytical query speedup** and **15.9x Zstd Parquet compression** while retaining full open-table exit portability.

Under OMB Circular A-94 (`3.0%` real discount rate), the platform avoids **`$1,279,800` (`50.4%`)** in 5-year undiscounted hard spend (**`$1,174,820` Present Value**; `26.1%–55.6%` across stress-tested scenarios), stays **cash-flow positive from Year 1**, avoids multi-year **GASB 96 SBITA** balance-sheet liability, and reclaims an estimated **1.2 FTE/year** (non-additive) from manual statutory reconciliation to sustain a slim **6-FTE** office without shadow IT (`5-Year-TCO-Model.md`, `Org-Chart-and-Central-IT-RACI.md`).

## 2. Three-Year Integrated Roadmap (Priority → Budget → Governance)

- **Year 1 — Foundation, Workload Isolation & Top-Down Governance:** Stand up dual-server OLTP/OLAP separation, 10th-day frozen census snapshots (`snapshot_type = 'census'`, `snapshot_version`), Dagster overnight orchestration with failure alerts, OpenMetadata Business Glossary & dual-axis (`L1–L4 × T1–T4`) FERPA tagging, PostgreSQL/Superset RLS, and Central IT vs. IR RACI boundaries.
- **Year 2 — Accessible Self-Service BI, Intake SLAs & Statutory Automation:** Certify the `EduOSS Executive Command Center` in Apache Superset (WCAG 2.1 AA / Okabe-Ito palettes, `n < 10` suppression), deploy zero-egress local **EduAI**, launch Frappe Helpdesk 4-tier SLAs + Data Cookbook KB deflection, and automate IPEDS (EF/GR/DCS), NCES ACTS, State SLDS, and Common Data Set pipelines.
- **Year 3 — Integrated Planning, Accreditation & Continuous Assurance:** Operationalize 5-year SEM cohort-survival and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) planning, Evidence-as-Code accreditation matrices linked to institutional learning/budget cycles, and scheduled `make compliance-audit` + quarterly privilege recertification.

## 3. Executive Decisions & Stage-Gate Authorizations Requested

| Decision / Gate | Accountable Owner(s) | Action Requested |
| :--- | :--- | :--- |
| **1. FY1 Infrastructure & IdP Perimeter** | CIO, CFO | Authorize campus VPC VMs (`16 vCPU / 64 GiB RAM` across Server 1 & 2, or Center Node), one-time `$7k` `>=256GB` local AI node, `$3k/yr` WORM DR storage, and Campus IdP (OIDC/SAML + MFA) cutover. |
| **2. Dual-Control Census Restatement Policy** | Provost, IR Director, Registrar | Mandate `P2` dual-control sign-off (`IR Director + Registrar/CFO`) for any `snapshot_version > 1` restatement after 10th-day census freeze. |
| **3. Data Governance & HECVAT 4 Gate** | Executive Data Committee, CISO, GC | Ratify the FERPA/GLBA Charter and require HECVAT 4.1.6 + VPAT 2.5Rev / WCAG 2.1 AA scoring for all new vendor integrations (e.g., CRM). |
| **4. Slim 6-FTE Role & Upskilling Charter** | Executive Director (IR), CFO | Adopt the 6-FTE operating model (ED/AD-led governance; BI split across Analysts & Engineers) with `$5k/yr` recurring industry-standard training. |

---

# 5-Year Total Cost of Ownership (TCO): AI-Assisted OSS vs. Enterprise SaaS

- **Status:** Reference Template (Phase 7 Baseline — Customize with Institution Vendor Quotes, Discount Rate, Fringe Rate & Budget Dates)
- **Methodology & Standards Alignment:** [OMB Circular A-94 (2023)](https://www.whitehouse.gov/omb/information-for-agencies/circulars/) (constant-dollar cash flows, discounted Present Value of Costs, mandatory sensitivity analysis, sunk-cost exclusion), **GASB Statement No. 96** (SBITA accounting treatment; FASB ASC 350-40 for private institutions), **NACUBO FARM / TBM** (full-cost towers & CapEx/OpEx separation), and **Forrester TEI** (risk-adjusted contingency & strict separation of hard budget avoidance from soft capacity reclaim).

---

## 1. Standards & Baseline Model Parameters (Regional/R2 Profile)

- **Institution Profile:** ~18,000 Fall headcount regional/R2 public university (6 colleges, 45 departments, 85 majors; 120,000+ historical person records across 8 years) operating the slim **6-FTE** IR & Analytics org structure (`Org-Chart-and-Central-IT-RACI.md`).
- **Dollar Basis & Discount Rate (OMB Circular A-94):** Constant FY2026 dollars (real basis) over a 5-year lifecycle (`t = 1..5`), discounted at **`r = 3.0%` real** (`PVC = sum(CF_t / (1 + r)^t)`). Replace with your institution's current OMB A-94 real rate or capital hurdle rate.
- **Fully Loaded FTE Rates:** Market-competitive regional/R2 bands (base salary + `~32%` higher-ed fringe benefits): **`$140,000 / year`** (`~$106.1k` blended base) for internal Data & Analytics Engineering (`1.5 FTE`) so HR can recruit and retain industry-grade dbt/Dagster/platform talent, and **`$125,000 / year`** (`~$94.7k` base) for SaaS platform administration (`1.0 FTE`) and Central IT shared infra/security ops (`0.15 FTE` OSS vs. `0.05 FTE` SaaS). Both options share the same 6-FTE IR office.
- **Sunk Costs Excluded:** Existing transactional SIS/ERP licensing and baseline campus networking are excluded from both columns.
- **GASB 96 (SBITA) Accounting Note:** Multi-year commercial SaaS subscriptions (`$1,800,000` across DW, ELT, orchestration, catalog, BI, ITSM, and AI) generally require balance-sheet capitalization as a **right-to-use subscription asset + SBITA liability** under GASB Statement No. 96 (adding annual amortization schedules and audit workpapers). Self-hosted open-source software on university VMs avoids multi-year SBITA liability recognition.
- **Compute & Local AI Hardware:** Dual-server on-prem/VPC VMs (`$12,000 / yr` for `16 vCPU / 64 GiB RAM` total — `2 × 8 vCPU / 32 GiB` across Server 1 & Server 2 + block storage, sized for the full containerized stack + per-user analyst containers accessed over HTTPS), off-site S3/Object-Lock WORM DR storage (`$3,000 / yr`), and a one-time Year-1 CapEx Ultra-class local AI node (`$7,000`, `>= 256 GB` unified memory/VRAM) for high-throughput concurrent campus-wide Ollama inference and larger multi-agent models (`$0` per-token fees, zero third-party FERPA AI DPA/BAA spend).

## 2. Five-Year Hard Cost Comparison (TBM Full-Cost Towers, Constant FY2026$)

| TBM Cost Tower | Enterprise SaaS (5-Yr) | EduOSS + Local AI (5-Yr) | 5-Yr Delta |
| :--- | :---: | :---: | :---: |
| Compute & Storage Infrastructure | `$325,000` (Cloud DW) | `$60,000` (On-Prem/VPC VMs) | **`-$265,000`** |
| Off-Site WORM DR & Backup Storage | `$15,000` (`$3k/yr`) | `$15,000` (`$3k/yr` Object Lock) | `$0` |
| Ingestion / CDC Connectors | `$180,000` (Fivetran) | `$0` (OSS `dlt` / Debezium) | **`-$180,000`** |
| Transformation & Orchestration | `$240,000` (dbt Cloud / Astro) | `$0` (OSS dbt Core + Dagster) | **`-$240,000`** |
| Data Catalog & Governance | `$450,000` (Collibra / Alation) | `$0` (OSS OpenMetadata) | **`-$450,000`** |
| BI & Visualization Licensing | `$350,000` (Tableau / Power BI) | `$0` (OSS Apache Superset) | **`-$350,000`** |
| ITSM / Knowledge Base / PM | `$210,000` (ServiceNow / Jira) | `$0` (OSS Frappe / Zensical) | **`-$210,000`** |
| AI Hardware / Assistants | `$45,000` (Enterprise AI seats) | `$7,000` (Y1 CapEx `>=256GB` AI Node) | **`-$38,000`** |
| Internal Platform Labor (incl. 32% fringe) | `$625,000` (`1.0 FTE @ $125k`) | `$1,050,000` (`1.5 FTE @ $140k`) | `+$425,000` |
| Central IT Shared Infra & Security Ops | `$31,250` (`0.05 FTE/yr`) | `$93,750` (`0.15 FTE/yr`) | `+$62,500` |
| Implementation (SI) & Staff Upskilling | `$70,000` (`$55k` SI + `$3k/yr`) | `$25,000` (`$5k/yr` training) | **`-$45,000`** |
| Risk Contingency (`10%` of OSS Non-Labor) | `$0` *(see High-Growth case)* | `$10,700` (`10%` of `$107k`) | `+$10,700` |
| **5-Year Undiscounted Hard TCO** | **`$2,541,250`** | **`$1,261,450`** | **`-$1,279,800 (50.4% Savings)`** |
| **OMB A-94 Present Value of Costs (`r = 3.0%`)** | **`$2,330,657`** | **`$1,155,837`** | **`-$1,174,820 (50.4% PV Savings)`** |

## 3. Year 1–5 Cash-Flow Schedule & Break-Even (CapEx vs. Recurring OpEx)

Year 1 separates one-time outlays (`$55,000` SaaS SI vs. `$7,000` local AI CapEx + `$700` CapEx contingency) from recurring E&G operating costs (`$497,250/yr` SaaS vs. `$250,750/yr` EduOSS). EduOSS is **cash-flow positive from Year 1** (immediate break-even).

| Fiscal Year | Enterprise SaaS | EduOSS + Local AI | Annual Hard Savings | Cumulative Savings |
| :--- | :---: | :---: | :---: | :---: |
| Year 1 (incl. Y1 CapEx / SI) | `$552,250` | `$258,450` | **`$293,800`** | **`$293,800`** |
| Year 2 (Steady-State OpEx) | `$497,250` | `$250,750` | **`$246,500`** | **`$540,300`** |
| Year 3 (Steady-State OpEx) | `$497,250` | `$250,750` | **`$246,500`** | **`$786,800`** |
| Year 4 (Steady-State OpEx) | `$497,250` | `$250,750` | **`$246,500`** | **`$1,033,300`** |
| Year 5 (Steady-State OpEx) | `$497,250` | `$250,750` | **`$246,500`** | **`$1,279,800`** |
| **5-Year Total (Undiscounted)** | **`$2,541,250`** | **`$1,261,450`** | **`$1,279,800`** | **`50.4%`** |
| **OMB A-94 Present Value (`3.0%`)** | **`$2,330,657`** | **`$1,155,837`** | **`$1,174,820`** | **`50.4%`** |

## 4. Sensitivity & Risk-Adjusted Scenarios (OMB A-94 / Forrester TEI)

- **Conservative Stress Test:** Assumes a **20% higher-ed EDU discount** across all SaaS software/DW licenses (`-$360,000` over 5 yrs) **and** `+0.5 FTE` extra internal OSS engineering overhead (`2.0 FTE` at `$140k/yr` instead of `1.5 FTE`, `+$350,000` over 5 yrs).
- **Base Case (R2 Regional):** Table above (constant FY2026$, slim 6-FTE shop, `10%` OSS non-labor risk contingency).
- **High-Growth / Campus-Wide Viewer Expansion:** Models **6%/yr SaaS renewal escalators** across Years 2–5 plus `$18,000/yr` incremental BI viewer seats across 45 chairs, deans, and advisors in Years 2–5 (Apache Superset marginal viewer cost = `$0`).

| Scenario | 5-Yr SaaS | 5-Yr EduOSS | 5-Yr Hard Savings | OMB A-94 PVC Savings (`3%`) |
| :--- | :---: | :---: | :---: | :---: |
| Conservative Stress Test | `$2,181,250` | `$1,611,450` | **`$569,800 (26.1%)`** | **`$524,502 (26.2%)`** |
| **Base Case (R2 Regional)** | **`$2,541,250`** | **`$1,261,450`** | **`$1,279,800 (50.4%)`** | **`$1,174,820 (50.4%)`** |
| High-Growth / Viewer Expansion | `$2,842,604` | `$1,261,450` | **`$1,581,154 (55.6%)`** | **`$1,443,467 (55.5%)`** |

## 5. Non-Additive Value: Capacity Reinvestment & Exit Portability

*(Per Forrester TEI & university budget hygiene, soft capacity gains below are reported separately and are **not** added to the hard budget savings above.)*

- **Reinvested Staff Capacity (Supports the Slim 6-FTE Org Model):** Automated IPEDS/ACTS/SLDS pipelines (`make dbt-build` + `state_slds_export.py`), Evidence-as-Code (`render_accreditation_matrix.py`), and Frappe Helpdesk / Zensical Cookbook KB deflection reclaim an estimated **1.2 FTE/year** (`~$150,000/yr` equivalent capacity) of manual compliance reconciliation — enabling a slim **6-FTE** team to deliver executive BI storytelling and SEM modeling without hiring standalone BI Developer or Governance Specialist FTEs.
- **Open-Table Exit Portability (Residual Value):** All Gold marts and historical snapshots live in open **Zstd Parquet / DuckDB** inside S3-compatible MinIO (`lakehouse-gold`). Migrating to Snowflake, BigQuery, or Databricks in Year 4 requires `$0` proprietary extraction fees.
- **Institution Customization Note:** Replace illustrative SaaS quotes, internal FTE fringe rates, and the `3.0%` OMB A-94 discount rate with campus-specific Procurement & Budget Office figures prior to Board Finance Committee submission (see `ROADMAP.md` `M2.4` / `M2.5`).
