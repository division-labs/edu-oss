---
brief: Three-year institutional data modernization memo and five-year open-source
  vs. commercial SaaS TCO analysis.
owner: Executive Director of Institutional Research, Data & Analytics
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: annual
rag_eligible: true
---

# 3-Year Institutional Data & Analytics Modernization Memo

- **To:** President, Provost, Chief Financial Officer, Chief Information Officer
- **From:** Executive Director of Institutional Research, Data & Analytics
- **Status:** Reference Decision Memo (Phase 7 — Assign Campus Owners, Budget Gates & Target Dates Before Adoption)
- **Standards Alignment:** SCUP Integrated Planning, EDUCAUSE/NACUBO Data Governance, OMB Circular A-94 (2023), GASB 96 (SBITAs), FERPA (34 CFR Part 99), GLBA Safeguards, ADA Title II / WCAG 2.1 AA

---

## 1. Executive Summary & Institutional Case

Campus decision-making is slowed by two structural bottlenecks: analytical queries hitting live transactional SIS replicas during registration and census windows, and shadow spreadsheets yielding conflicting headcounts across units. `edu-oss` replaces this pattern with an isolated dual-server open-source lakehouse (`PostgreSQL 16 + PgBouncer` OLTP on Server 1; `MinIO + DuckDB + dbt Core` OLAP on Server 2), delivering a verified 30.8x analytical query speedup and 15.9x Zstd Parquet compression while preserving full open-table exit portability.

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

---

# 5-Year Total Cost of Ownership (TCO): AI-Assisted OSS vs. Enterprise SaaS

- **Status:** Reference Template (Phase 7 Baseline — Customize with Institution Vendor Quotes, Discount Rate, Fringe Rate & Budget Dates)
- **Methodology & Standards Alignment:** [OMB Circular A-94 (2023)](https://www.whitehouse.gov/omb/information-for-agencies/circulars/) (constant-dollar cash flows, discounted Present Value of Costs, mandatory sensitivity analysis, sunk-cost exclusion), GASB Statement No. 96 (public SBITA accounting treatment; FASB ASC 350-40 for private institutions), NACUBO FARM / TBM (full-cost towers & CapEx/OpEx separation), and Forrester TEI (risk-adjusted contingency & strict separation of hard budget avoidance from soft capacity reclaim).

---

## 1. Standards & Baseline Model Parameters (Regional / R2 Profile)

- **Institution Profile:** ~18,000 Fall headcount regional/R2 public university (6 colleges, 45 departments, 85 majors; 120,000+ historical person records across 8 years) operating the slim 6-FTE IR & Analytics org structure ([Stewards & RACI](../governance/steward-directory-and-raci.md)).
- **Dollar Basis & Discount Rate (OMB Circular A-94):** Constant FY2026 dollars (real basis) over a 5-year lifecycle (`t = 1..5`), discounted at `r = 3.0%` real (`PVC = sum(CF_t / (1 + r)^t)`). Replace with your institution's current OMB A-94 real rate or capital hurdle rate.
- **Fully Loaded FTE Rates:** Market-competitive regional/R2 bands (base salary plus 32% higher-ed fringe benefits): `$140,000/yr` (approx. `$106.1k` blended base) for internal Data & Analytics Engineering (`1.5 FTE`) to support recruiting and retaining dbt/Dagster/platform talent, and `$125,000/yr` (approx. `$94.7k` base) for SaaS platform administration (`1.0 FTE`) and Central IT shared infra/security ops (`0.15 FTE` OSS vs. `0.05 FTE` SaaS). Both options share the same 6-FTE IR office.
- **Sunk Costs Excluded:** `edu-oss` is an analytics, governance, and reporting layer that complements your existing campus ERP/SIS (Banner, Colleague, PeopleSoft, Workday, or Jenzabar). Existing transactional ERP/SIS licensing and baseline campus networking remain unchanged and are excluded from both columns.
- **GASB 96 (SBITA) Accounting Note:** Multi-year commercial SaaS subscriptions (`$1,800,000` across DW, ELT, orchestration, catalog, BI, ITSM, and AI) generally require balance-sheet capitalization as a right-to-use subscription asset and SBITA liability under GASB Statement No. 96 (adding annual amortization schedules and audit workpapers). Private institutions follow FASB ASC 350-40. Self-hosted open-source software on university VMs avoids multi-year SBITA liability recognition.
- **Compute & Local AI Hardware:** Dual-server on-prem/VPC VMs (`$12,000/yr` for `16 vCPU / 64 GiB RAM` total, `2 × 8 vCPU / 32 GiB` across Server 1 & Server 2 plus block storage, sized for the full containerized stack and per-user analyst containers over HTTPS), off-site S3/Object-Lock WORM DR storage (`$3,000/yr`), and a one-time Year-1 CapEx local AI node (`$7,000`, `>= 256 GB` unified memory/VRAM) scoped for IR/data office and institutional leadership Ollama inference (~25 office and leadership seats, not campus-wide faculty or student AI traffic, while Apache Superset serves broader campus BI viewers at `$0` marginal seat cost with `$0` per-token fees and zero third-party FERPA/GLBA AI DPA legal delays).

## 2. Five-Year Hard Cost Comparison (TBM Full-Cost Towers, Constant FY2026$)

| TBM Cost Tower | Enterprise SaaS (5-Yr) | EduOSS + Local AI (5-Yr) | 5-Yr Delta |
| :--- | :---: | :---: | :---: |
| Compute & Storage Infrastructure | $325,000 (Cloud DW) | $60,000 (On-Prem/VPC VMs) | -$265,000 |
| Off-Site WORM DR & Backup Storage | $15,000 ($3k/yr) | $15,000 ($3k/yr Object Lock) | $0 |
| Ingestion / CDC Connectors | $180,000 (Fivetran) | $0 (OSS `dlt` / Debezium) | -$180,000 |
| Transformation & Orchestration | $240,000 (dbt Cloud / Astro) | $0 (OSS dbt Core + Dagster) | -$240,000 |
| Data Catalog & Governance | $450,000 (Collibra / Alation) | $0 (OSS OpenMetadata) | -$450,000 |
| BI & Visualization Licensing | $350,000 (Tableau / Power BI) | $0 (OSS Apache Superset) | -$350,000 |
| ITSM / Knowledge Base / PM | $210,000 (ServiceNow / Jira) | $0 (OSS Frappe / Zensical) | -$210,000 |
| AI Hardware / Assistants | $45,000 (25 IR + leadership AI seats) | $7,000 (Y1 CapEx `>=256GB` node) | -$38,000 |
| Internal Platform Labor (incl. 32% fringe) | $625,000 (1.0 FTE @ $125k) | $1,050,000 (1.5 FTE @ $140k) | +$425,000 |
| Central IT Shared Infra & Security Ops | $31,250 (0.05 FTE/yr) | $93,750 (0.15 FTE/yr) | +$62,500 |
| Implementation (SI) & Staff Upskilling | $70,000 ($55k SI + $3k/yr) | $25,000 ($5k/yr training) | -$45,000 |
| Risk Contingency (10% of OSS Non-Labor) | $0 *(see High-Growth case)* | $10,700 (10% of $107k) | +$10,700 |
| 5-Year Undiscounted Hard TCO | $2,541,250 | $1,261,450 | -$1,279,800 (50.4% savings) |
| OMB A-94 Present Value of Costs (`r = 3.0%`) | $2,330,657 | $1,155,837 | -$1,174,820 (50.4% PV savings) |

## 3. Color of Money & Year 1–5 Cash-Flow Schedule

University finance committees separate one-time outlays (capital reserves, state modernization funds, or Title III grants) from recurring Educational & General (E&G) base budget obligations. Year 1 carries one-time outlays of `$55,000` (SaaS SI) vs. `$7,700` (EduOSS local AI CapEx plus `$700` contingency), while steady-state recurring E&G operating spend is `$497,250/yr` (SaaS) vs. `$250,750/yr` (EduOSS) — saving `$246,500/yr` in base budget with immediate Year-1 break-even.

| Fiscal Year | Enterprise SaaS | EduOSS + Local AI | Annual Hard Savings | Cumulative Savings |
| :--- | :---: | :---: | :---: | :---: |
| Year 1 (incl. Y1 CapEx / SI) | $552,250 | $258,450 | $293,800 | $293,800 |
| Year 2 (Steady-State E&G) | $497,250 | $250,750 | $246,500 | $540,300 |
| Year 3 (Steady-State E&G) | $497,250 | $250,750 | $246,500 | $786,800 |
| Year 4 (Steady-State E&G) | $497,250 | $250,750 | $246,500 | $1,033,300 |
| Year 5 (Steady-State E&G) | $497,250 | $250,750 | $246,500 | $1,279,800 |
| 5-Year Total (Undiscounted) | $2,541,250 | $1,261,450 | $1,279,800 | 50.4% |
| OMB A-94 Present Value (3.0%) | $2,330,657 | $1,155,837 | $1,174,820 | 50.4% |

## 4. Sensitivity & Risk-Adjusted Scenarios (OMB A-94 / Forrester TEI)

- **Conservative Stress Test:** Assumes a 20% higher-ed EDU consortium discount across all SaaS software/DW licenses (`-$360,000` over 5 years) plus `+0.5 FTE` extra internal OSS engineering overhead (`2.0 FTE` at `$140k/yr` instead of `1.5 FTE`, `+$350,000` over 5 years).
- **Base Case (R2 Regional):** Baseline table above (constant FY2026$, slim 6-FTE shop, 10% OSS non-labor risk contingency).
- **High-Growth / Campus-Wide Viewer Expansion:** Models 3.5%/yr real above-CPI SaaS renewal escalators across Years 2–5 (~6%–6.5% nominal minus CPI, preserving OMB A-94 constant-dollar consistency) plus `$18,000/yr` in incremental BI viewer seats across 45 chairs, deans, and advisors in Years 2–5 (Apache Superset marginal viewer cost is `$0`).

| Scenario | 5-Yr SaaS | 5-Yr EduOSS | 5-Yr Hard Savings | OMB A-94 PVC Savings (3.0%) |
| :--- | :---: | :---: | :---: | :---: |
| Conservative Stress Test | $2,181,250 | $1,611,450 | $569,800 (26.1%) | $524,502 (26.2%) |
| Base Case (R2 Regional) | $2,541,250 | $1,261,450 | $1,279,800 (50.4%) | $1,174,820 (50.4%) |
| High-Growth / Viewer Expansion | $2,743,738 | $1,261,450 | $1,482,288 (54.0%) | $1,355,707 (54.0%) |

## 5. Institutional Size Presets & Already-Owned Campus Tools (Brownfield)

Most campuses do not start from a blank sheet: an institution may already fund Microsoft 365 A5 / Power BI or ServiceNow through a campus or state-system master agreement that cannot be canceled. Claiming hard savings on those towers overstates net budget relief. Likewise, even at R1 scale, central IR offices rarely exceed 8–10 FTE and often bridge undergraduate/graduate survey and reporting capacity with Graduate Assistants (GAs) while dedicating 3.0 FTE to platform and analytics engineering. The table below compares five realistic higher-ed profiles, including a Brownfield Regional/R2 campus excluding already-owned BI (`$350k`) and ITSM (`$210k`) and an **On-Prem Reporting ODS** campus comparing against a licensed SQL Server / Oracle reporting ODS and legacy BI stack, all generated directly by `07-executive-strategy-and-tco/tco_calculator.py`.

| Institutional Profile | Y1 One-Time (SaaS / OSS) | Recurring E&G Delta | 5-Yr TCO (SaaS / OSS) | 5-Yr Hard Savings | OMB A-94 PVC Savings |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Community College / Small Liberal Arts (4.5k, 3-FTE IR) | $25,000 / $4,400 | -$79,580/yr | $1,026,250 / $607,750 | $418,500 (40.8%) | $384,453 (40.8%) |
| Regional / R2 Public University (18k, 6-FTE IR) | $55,000 / $7,700 | -$246,500/yr | $2,541,250 / $1,261,450 | $1,279,800 (50.4%) | $1,174,820 (50.4%) |
| Regional / R2 Brownfield (Already Owns Campus BI & ITSM) | $38,000 / $7,700 | -$134,500/yr | $1,964,250 / $1,261,450 | $702,800 (35.8%) | $645,388 (35.8%) |
| Regional / R2 On-Prem Reporting ODS (Licensed SQL Server / Oracle ODS + Legacy BI) | $20,000 / $7,700 | -$90,750/yr | $1,727,500 / $1,412,450 | $315,050 (18.2%) | $280,948 (17.7%) |
| R1 University / Multi-Campus System (42k, 8–10 FTE IR incl. GAs) | $110,000 / $15,400 | -$372,600/yr | $4,831,250 / $2,873,650 | $1,957,600 (40.5%) | $1,798,244 (40.6%) |

*(Note: Because the On-Prem Reporting ODS profile migrates off an incumbent warehouse rather than evaluating a greenfield purchase, its 5-year EduOSS figure includes 2 terms of Tick-Tock parallel-run overlap conservatively priced on a 2-semester/yr basis: `+$151,000` in Year 1, reaching break-even in Year 2.)*

### Running Custom Campus Scenarios (`tco_calculator.py`)

`07-executive-strategy-and-tco/tco_calculator.py` has zero external dependencies (Python 3.11+ stdlib) and models custom team sizes, state fringe/pension rates, public (GASB 96) vs. private (FASB ASC 350-40) accounting, already-owned SaaS contracts, Tick-Tock parallel-run overlap terms, EDU discounts, real above-CPI SaaS/labor escalators, campus viewer counts, and Year-1 grant offsets.

```bash
# Compare all five built-in institutional presets (including onprem-ods with 2-term Tick-Tock overlap)
python3 07-executive-strategy-and-tco/tco_calculator.py --compare-all

# Regional/R2 campus with 42% state fringe, already-owned Power BI & ServiceNow, and 20% EDU discount
python3 07-executive-strategy-and-tco/tco_calculator.py \
  --profile regional-r2 \
  --already-own bi,itsm \
  --fringe-rate 0.42 \
  --edu-discount 0.20

# Test cloud IaaS VMs, Year-1 hiring-lag contractor, 15% contingency, 3.5% real SaaS hike, and -3%/yr enrollment decline
python3 07-executive-strategy-and-tco/tco_calculator.py \
  --profile regional-r2 \
  --oss-vm-annual 28000 \
  --oss-y1-contractor 45000 \
  --contingency-rate 0.15 \
  --saas-escalator 0.035 \
  --enrollment-change -0.03

# Export a baseline JSON file, customize with campus vendor quotes, and render a Board memo table
python3 07-executive-strategy-and-tco/tco_calculator.py --profile small-college --export-config campus_tco.json
python3 07-executive-strategy-and-tco/tco_calculator.py --config campus_tco.json --format markdown
```

## 6. Non-Additive Value: Capacity Reinvestment & Exit Portability

*(Per Forrester TEI and university budget practice, soft capacity gains below are reported separately and are not added to the hard budget savings above.)*

- **Reinvested Staff Capacity (Supports the Slim 6-FTE Model):** Automated IPEDS/ACTS/SLDS pipelines (`make dbt-build` and `state_slds_export.py`), Evidence-as-Code (`render_accreditation_matrix.py`), and Frappe Helpdesk / Data Cookbook KB deflection reclaim an estimated 1.2 FTE/year (~`$150,000/yr` equivalent capacity) of manual compliance reconciliation — enabling a 6-FTE team to deliver executive BI storytelling and SEM modeling without hiring standalone BI Developer or Governance Specialist positions.
- **Open-Table Exit Portability (Residual Value):** All Gold marts and historical snapshots live in open Zstd Parquet / DuckDB inside S3-compatible MinIO (`lakehouse-gold`). Migrating to Snowflake, BigQuery, or Databricks in Year 4 requires `$0` proprietary extraction fees.
- **Institution Customization Note:** Replace illustrative SaaS quotes, fringe rates, and the 3.0% OMB A-94 discount rate with campus-specific Procurement and Budget Office figures prior to Board Finance Committee submission.
