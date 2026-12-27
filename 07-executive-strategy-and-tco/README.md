# Phase 7: Vendor Landscape, HECVAT 4 & Executive Strategy

- **Tick-Tock Cadence:** Term 1 (`Plan & Resource` — Plan Signoff)
- **Architectural & Operational Rationale:** Good technical architecture still has to earn institutional buy-in at the executive table. Pairing an honest 5-year TCO comparison (low-cost open-source + local AI vs. commercial SaaS) with a 3-year modernization roadmap, a 15-point HECVAT 4 procurement rubric, and a realistic 6-FTE slim-team org chart with Central IT RACI boundaries gives Presidents, CFOs, and CIOs everything they need to move forward confidently without creating shadow IT.

---

## Directory Layout

```text
07-executive-strategy-and-tco/
├── README.md                          # This guide & deliverable checklist
├── 3-Year-Modernization-Memo.md       # Executive memo for President, Provost, CFO & CIO
├── 5-Year-TCO-Model.md                # OSS+AI vs. Commercial SaaS 5-year cost comparison
├── tco_calculator.py                  # Standalone higher-ed TCO scenario calculator (CLI + JSON)
├── HECVAT-4-RFP-Rubric.md             # 15-Point HECVAT 4 security, FERPA, and AI vendor rubric
├── Org-Chart-and-Central-IT-RACI.md   # 6-FTE IR/Analytics Mermaid Org Chart & Central IT RACI
└── tests/
    └── test_tco_calculator.py         # Unit tests for TCO scenarios & OMB A-94 discounting
```

---

## Deliverables Checklist

- [x] **3-Year Modernization Memo (`3-Year-Modernization-Memo.md`):** Reference roadmap template for transitioning from legacy SIS reporting replicas to an isolated dual-server lakehouse, governed metrics, automated compliance, and Strategic + Integrated Planning analytics.
- [x] **5-Year TCO Model & Scenario Calculator (`5-Year-TCO-Model.md`, `tco_calculator.py`):** OMB Circular A-94 (2023), GASB 96 (SBITA) / FASB ASC 350-40, TBM, and Forrester TEI-aligned financial comparison template and standalone CLI calculator with institutional presets (`small-college`, `regional-r2`, `brownfield-campus`, `onprem-ods`, `r1-system`), Tick-Tock parallel-run & backfill overlap proration (`--parallel-run-terms`, `--terms-per-year`), already-owned campus contract exclusions, color-of-money (One-Time vs. Recurring E&G) reporting, open-table exit portability, and non-additive compliance capacity reclaim.
- [x] **HECVAT 4 RFP Rubric (`HECVAT-4-RFP-Rubric.md`):** Weighted 100-point evaluation rubric template aligned with EDUCAUSE HECVAT 4 (2025) covering FERPA & GLBA Safeguards Rule, ADA Title II / WCAG 2.1 AA, open-format exit portability, and AI zero-training governance.
- [x] **6-FTE Org Chart & Central IT RACI (`Org-Chart-and-Central-IT-RACI.md`):** Reference slim-team organizational structure (Mermaid org chart; ED/AD-led governance from the top; BI development split between IR Analysts and Data Engineers by strength) and single-Accountable RACI boundaries across IR, Analytics Engineering, Domain Stewards, Central IT, and General Counsel / ISO.

---

## Reference Standards & Stakeholder Alignment

- **Standards & Texts:** EDUCAUSE (2025) *HECVAT 4*; Fournier (2017) *The Manager's Path*; DeGrandis (2022) *Making Work Visible*.
- **Stakeholder Value:**
  - **CIO & Central IT:** HECVAT 4 RFP Rubric and Central IT RACI matrix.
  - **CFO & Enrollment VP:** 5-Year TCO Model and 3-Year Modernization Memo.

---

## Official External Templates & Standards

`edu-oss` is an Apache-2.0 open-source reference platform and does not redistribute copyrighted third-party templates (such as EDUCAUSE HECVAT workbooks, ITI VPAT templates, Common Data Set questionnaires, or CIS Benchmark PDFs). Only authoritative external templates and public standards that map directly to `edu-oss` layers are linked below; components without a universal external rubric continue to use `edu-oss`'s own version-controlled schemas.

| EduOSS Component | Official Template / Standard | Official Source | Redistribution Policy |
| :--- | :--- | :--- | :--- |
| Phase 7 — IT Security, Privacy & AI Procurement | EDUCAUSE HECVAT 4.1.6 (`hecvat416.xlsx`) | [educause.edu/higher-education-community-vendor-assessment-toolkit](https://www.educause.edu/higher-education-community-vendor-assessment-toolkit) | Link-only (EDUCAUSE copyright; free for higher-ed institutions and vendors, no third-party repo redistribution). Pair with [`HECVAT-4-RFP-Rubric.md`](./HECVAT-4-RFP-Rubric.md). |
| Phase 4 & 7 — IT Accessibility (`ITAC`) | ITI VPAT 2.5Rev (`WCAG` & `508` editions, April 2025) | [itic.org/voluntary-product-accessibility-template-vpat](https://www.itic.org/voluntary-product-accessibility-template-vpat/) | Link-only (ITI registered trademark; free official download to produce an Accessibility Conformance Report / ACR). |
| Phase 6 — Common Data Set (`mart_cds_*`) | Common Data Set (CDS) Official Templates (Excel, Word, Fillable PDF) | [commondataset.org](https://commondataset.org/) | Link-only (College Board / Peterson's / U.S. News collaborative standard; download current annual cycle directly). |
| Phase 6 — IPEDS & ACTS Federal Reporting | NCES IPEDS DCS File Specifications & ACTS Aggregator Specs | [nces.ed.gov/ipeds](https://nces.ed.gov/ipeds) | U.S. Government public domain (link directly to canonical annual NCES specs). |
| Phase 3 — FERPA & Data Sharing (DUAs) | U.S. Dept. of Education SPPO / PTAC Data-Sharing & De-Identification Guides | [studentprivacy.ed.gov/resources](https://studentprivacy.ed.gov/resources) | U.S. Government public domain (referenced in [`../03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md`](../03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md)). |
| Phase 1, 2 & 7 — Infrastructure, Container & AI Risk | NIST SP 800-53 Rev 5, SP 800-190, SP 800-61, NIST AI RMF 1.0 & CIS Docker/Linux Benchmarks | [csrc.nist.gov](https://csrc.nist.gov/) · [github.com/usnistgov/oscal-content](https://github.com/usnistgov/oscal-content) · [cisecurity.org](https://www.cisecurity.org/) | NIST: public domain (machine-readable OSCAL JSON). CIS: link-only (free with registration, no redistribution). |
| Phase 7 — Public-Sector TCO & SBITA Accounting | OMB Circular A-94 (2023) & GASB Statement No. 96 (SBITAs) / NACUBO FARM | [whitehouse.gov/omb/information-for-agencies/circulars](https://www.whitehouse.gov/omb/information-for-agencies/circulars/) · [gasb.org](https://www.gasb.org/) | U.S. Government public domain (OMB A-94); link-only (GASB / NACUBO). Implemented in [`5-Year-TCO-Model.md`](./5-Year-TCO-Model.md). |
| Phase 1 — Architecture Decisions | MADR (Markdown Any Decision Records) | [adr.github.io/madr](https://adr.github.io/madr/) | Open template already adopted in [`../docs/ADR-TEMPLATE.md`](../docs/ADR-TEMPLATE.md). |
