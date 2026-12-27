# 5-Year Total Cost of Ownership (TCO): AI-Assisted OSS vs. Enterprise SaaS

- **Status:** Reference Template (Phase 7 Baseline — Customize with Institution Vendor Quotes, Discount Rate, Fringe Rate & Budget Dates)
- **Methodology & Standards Alignment:** [OMB Circular A-94 (2023)](https://www.whitehouse.gov/omb/information-for-agencies/circulars/) (constant-dollar cash flows, discounted Present Value of Costs, mandatory sensitivity analysis, sunk-cost exclusion), GASB Statement No. 96 (public SBITA accounting treatment; FASB ASC 350-40 for private institutions), NACUBO FARM / TBM (full-cost towers & CapEx/OpEx separation), and Forrester TEI (risk-adjusted contingency & strict separation of hard budget avoidance from soft capacity reclaim).

---

## 1. Standards & Baseline Model Parameters (Regional / R2 Profile)

- **Institution Profile:** ~18,000 Fall headcount regional/R2 public university (6 colleges, 45 departments, 85 majors; 120,000+ historical person records across 8 years) operating the slim 6-FTE IR & Analytics org structure (`Org-Chart-and-Central-IT-RACI.md`).
- **Dollar Basis & Discount Rate (OMB Circular A-94):** Constant FY2026 dollars (real basis) over a 5-year lifecycle (`t = 1..5`), discounted at `r = 3.0%` real (`PVC = sum(CF_t / (1 + r)^t)`). Replace with your institution's current OMB A-94 real rate or capital hurdle rate.
- **Fully Loaded FTE Rates:** Market-competitive regional/R2 bands (base salary plus 32% higher-ed fringe benefits): `$140,000/yr` (approx. `$106.1k` blended base) for internal Data & Analytics Engineering (`1.5 FTE`) to support recruiting and retaining dbt/Dagster/platform talent, and `$125,000/yr` (approx. `$94.7k` base) for SaaS platform administration (`1.0 FTE`) and Central IT shared infra/security ops (`0.15 FTE` OSS vs. `0.05 FTE` SaaS). Both options share the same 6-FTE IR office.
- **Sunk Costs Excluded vs. Avoidable Reporting Infrastructure:** `edu-oss` is an analytics, governance, and reporting layer that sits downstream of your existing campus ERP/SIS (Banner, Colleague, PeopleSoft, Workday, or Jenzabar). Existing transactional ERP/SIS licensing and baseline campus networking remain unchanged and are excluded from both columns. By landing read-only extracts into `edu-oss`'s decoupled `postgres_ods` copy + DuckDB/MinIO lakehouse, campuses also avoid expanding bundled ERP database licenses (e.g., Oracle ASFU/restricted-use reporting cores or separate SQL Server Enterprise reporting ODS clusters) when blending non-ERP sources like Canvas, Slate, PowerFAIDS, and NSC.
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

Most campuses do not start from a blank sheet: an institution may already fund Microsoft 365 A5 / Power BI or ServiceNow through a campus or state-system master agreement that cannot be canceled. Claiming hard savings on those towers overstates net budget relief. Likewise, even at R1 scale, central IR offices rarely exceed 8–10 FTE and often bridge undergraduate/graduate survey and reporting capacity with Graduate Assistants (GAs) while dedicating 3.0 FTE to platform and analytics engineering. The table below compares five realistic higher-ed profiles — including a Brownfield Regional/R2 campus excluding already-owned BI (`$350k`) and ITSM (`$210k`) and an **On-Prem Reporting ODS** campus comparing against a licensed SQL Server / Oracle reporting ODS + legacy BI stack (zero Collibra/Snowflake spend) — all generated directly by `07-executive-strategy-and-tco/tco_calculator.py`.

| Institutional Profile | Y1 One-Time (SaaS / OSS) | Recurring E&G Delta | 5-Yr TCO (SaaS / OSS) | 5-Yr Hard Savings | OMB A-94 PVC Savings |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Community College / Small Liberal Arts (4.5k, 3-FTE IR) | $25,000 / $4,400 | -$79,580/yr | $1,026,250 / $607,750 | $418,500 (40.8%) | $384,453 (40.8%) |
| Regional / R2 Public University (18k, 6-FTE IR) | $55,000 / $7,700 | -$246,500/yr | $2,541,250 / $1,261,450 | $1,279,800 (50.4%) | $1,174,820 (50.4%) |
| Regional / R2 Brownfield (Already Owns Campus BI & ITSM) | $38,000 / $7,700 | -$134,500/yr | $1,964,250 / $1,261,450 | $702,800 (35.8%) | $645,388 (35.8%) |
| Regional / R2 On-Prem Reporting ODS (Licensed SQL Server / Oracle ODS + Legacy BI) | $20,000 / $7,700 | -$90,750/yr | $1,727,500 / $1,412,450 | $315,050 (18.2%) | $280,948 (17.7%) |
| R1 University / Multi-Campus System (42k, 8–10 FTE IR incl. GAs) | $110,000 / $15,400 | -$372,600/yr | $4,831,250 / $2,873,650 | $1,957,600 (40.5%) | $1,798,244 (40.6%) |

*(Note: Because the On-Prem Reporting ODS profile migrates off an incumbent warehouse rather than evaluating a greenfield purchase, its 5-year EduOSS figure includes 2 terms of Tick-Tock parallel-run overlap conservatively priced on a 2-semester/yr basis: `+$151,000` in Year 1, reaching break-even in Year 2.)*

### Running Custom Campus Scenarios (`tco_calculator.py`)

`07-executive-strategy-and-tco/tco_calculator.py` has zero external dependencies (Python 3.11+ stdlib) and models custom team sizes, state fringe/pension rates, public (GASB 96) vs. private (FASB ASC 350-40) accounting, already-owned SaaS contracts, EDU discounts, real above-CPI SaaS/labor escalators, campus viewer counts, and Year-1 grant offsets.

```bash
# Compare all five built-in institutional presets (including onprem-ods)
python3 07-executive-strategy-and-tco/tco_calculator.py --compare-all

# Inspect the On-Prem Reporting ODS baseline (includes 2-term Tick-Tock parallel overlap at 2 semesters/yr)
python3 07-executive-strategy-and-tco/tco_calculator.py --profile onprem-ods

# Model a 3-term quarter or summer-inclusive calendar with 2 terms of parallel-run overlap
python3 07-executive-strategy-and-tco/tco_calculator.py --profile onprem-ods --parallel-run-terms 2 --terms-per-year 3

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

## 6. Comparing `edu-oss` Against Typical Campus Baselines

Not every university is choosing between `edu-oss` and a `$2.5M` greenfield Snowflake + Collibra cloud stack. The table below frames how `edu-oss`'s financial and operational case maps across the four most common higher-ed starting points (without overstating hard savings where tools are already paid for):

| Typical Institutional Baseline | Where Hard Budget Impact Shows Up | Primary Operational & Governance Value | Recommended Cutover Path |
| :--- | :--- | :--- | :--- |
| **1. Direct ERP / Vendor ODS + Local Files** *(Banner ODS, `PS Query`, Jenzabar SQL + SAS/Excel freezes)* | Low current tool spend. Year-1 investment is primarily modest VM/AI hardware (`~$19k`) plus internal engineering capacity | Replaces fragile local census files with immutable snapshots, automated IPEDS/SLDS checks, RLS self-service BI, and catalog lineage | Tap ERP read-only standby into `postgres_ods` (default) and load historical census backfill at `Term 2 (Tock)` |
| **2. On-Prem Relational Warehouse / ODS** *(e.g., SQL Server Enterprise with Columnstore Indexes or Oracle reporting clone + SSIS/Power BI/Tableau)* | Eliminates or avoids future SQL Server Enterprise / Oracle reporting-core renewals and Windows ETL upkeep. Smaller Year-1 cash delta if BI is already covered under Microsoft A5 | Adds automated dbt tests/CI, physical `L1`/`L2` FERPA file isolation (Parquet/DuckDB), OpenMetadata lineage, SLA ticketing, and local FERPA-safe EduAI. Avoids Oracle ASFU non-ERP blending audits | Shadow-first: tap existing ODS views and load historical census backfill at `Term 2 (Tock)`, then reconcile to `0` variance across `Term 3` before retiring legacy ETL in `Term 4` |
| **3. Commercial Cloud Modern Data Stack** *(Snowflake / Databricks / Fabric + Fivetran + dbt Cloud + Collibra + Tableau + ServiceNow)* | Direct 5-year hard TCO avoidance (`$703k`–`$1.96M`, `35.8%`–`54.0%`, OMB A-94 PV positive in Year 1) and zero GASB 96 SBITA liability | Full feature parity on portable open-format Parquet/DuckDB with `$0` marginal viewer seat cost and zero proprietary egress lock-in | Progressive Tier 1–3 stand-up (`Term 2 Tock`) and full-term `dbt-audit-helper` parallel shadow run (`Term 3`) |
| **4. SaaS-Only ERP** *(Workday Student, Ethos-only Colleague, Populi, no direct SQL DB)* | Avoids third-party iPaaS/connector SaaS (`Fivetran`/`Informatica`) and commercial cloud DW consumption charges | Gives IR its own longitudinal relational ODS copy (`postgres_ods`) and immutable census snapshots for multi-year IPEDS `GR`/retention | Scheduled `dlt` REST/RaaS/SFTP extracts into `postgres_ods` (or `lakehouse` for minimal RAM) |

*(Tick-Tock Backfill & Parallel-Run Window: Under the 5-term integrated planning cycle, Term 1 covers authorization, Term 2 (Tock: Stand-Up Signoff) completes ERP custody and historical census backfill, and Term 3 (Tick/Tock) runs the full-term parallel shadow reconciliation from Census through EOT before legacy retirement in Term 4. The `onprem-ods` preset conservatively prices those 2 overlap terms on a 2-semester/yr basis (`1.0` full year = `+$151,000` in Year 1, breaking even in Year 2). Override `--parallel-run-terms`, `--terms-per-year`, or `--oss-y1-contractor` in `tco_calculator.py` to match your calendar and contractor backfill plan.)*

## 7. Non-Additive Value: Capacity Reinvestment & Exit Portability

*(Per Forrester TEI and university budget practice, soft capacity gains below are reported separately and are not added to the hard budget savings above.)*

- **Reinvested Staff Capacity (Supports the Slim 6-FTE Model):** Automated IPEDS/ACTS/SLDS pipelines (`make dbt-build` and `state_slds_export.py`), Evidence-as-Code (`render_accreditation_matrix.py`), and Frappe Helpdesk / Data Cookbook KB deflection reclaim an estimated 1.2 FTE/year (~`$150,000/yr` equivalent capacity) of manual compliance reconciliation — enabling a 6-FTE team to deliver executive BI storytelling and SEM modeling without hiring standalone BI Developer or Governance Specialist positions.
- **Open-Table Exit Portability (Residual Value):** All Gold marts and historical snapshots live in open Zstd Parquet / DuckDB inside S3-compatible MinIO (`lakehouse-gold`). Migrating to Snowflake, BigQuery, or Databricks in Year 4 requires `$0` proprietary extraction fees.
- **Institution Customization Note:** Replace illustrative SaaS quotes, fringe rates, and the 3.0% OMB A-94 discount rate with campus-specific Procurement and Budget Office figures prior to Board Finance Committee submission.
