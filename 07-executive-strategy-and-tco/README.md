# Phase 7: Vendor Landscape, HECVAT 4 & Executive Strategy

- **Timeline:** Weeks 27–28
- **Phase Milestone:** `phase-7-executive-capstone`
- **Architectural & Operational Rationale:** Good technical architecture still has to earn institutional buy-in at the executive table. Pairing an honest 5-year TCO comparison (low-cost open-source + local AI vs. commercial SaaS) with a 3-year modernization roadmap, a 15-point HECVAT 4 procurement rubric, and a realistic 8-FTE org chart with Central IT RACI boundaries gives Presidents, CFOs, and CIOs everything they need to move forward confidently without creating shadow IT.

---

## Directory Layout

```text
07-executive-strategy-and-tco/
├── README.md                          # This guide & deliverable checklist
├── 3-Year-Modernization-Memo.md       # Executive memo for President, Provost, CFO & CIO
├── 5-Year-TCO-Model.md                # OSS+AI vs. Commercial SaaS 5-year cost comparison
├── HECVAT-4-RFP-Rubric.md             # 15-Point HECVAT 4 security, FERPA, and AI vendor rubric
└── Org-Chart-and-Central-IT-RACI.md   # 8-FTE IR/Analytics Org Chart & Central IT RACI matrix
```

---

## Deliverables Checklist

- [x] **3-Year Modernization Memo (`3-Year-Modernization-Memo.md`):** Phased institutional roadmap transitioning from legacy SIS reporting replicas to an isolated dual-server lakehouse, governed metrics, automated compliance, and Strategic + Integrated Planning analytics.
- [x] **5-Year TCO Model (`5-Year-TCO-Model.md`):** Compared low-cost AI-assisted Open-Source Stack (`$1.00M` 5-yr TCO) against Enterprise SaaS equivalents (`$2.48M` 5-yr TCO, `59.6%` savings) across licensing, Compose-profile sizing, open-table exit portability, and `1.2 FTE/yr` capacity reclaimed.
- [x] **15-Point HECVAT 4 RFP Rubric (`HECVAT-4-RFP-Rubric.md`):** Weighted 100-point rubric aligned with EDUCAUSE HECVAT 4 (2025) covering FERPA & GLBA Safeguards Rule, ADA Title II / WCAG 2.1 AA, open-format exit portability, and AI zero-training governance.
- [x] **8-FTE Org Chart & Central IT RACI (`Org-Chart-and-Central-IT-RACI.md`):** Organizational structure and RACI boundaries across IR, Analytics Engineering, Domain Stewards, and Central IT (PostgreSQL RLS/`pgaudit` custody, quarterly FERPA privilege reviews, and dual-control snapshot restatement sign-offs).

---

## Reference Standards & Stakeholder Alignment

- **Standards & Texts:** EDUCAUSE (2025) *HECVAT 4*; Fournier (2017) *The Manager's Path*; DeGrandis (2022) *Making Work Visible*.
- **Stakeholder Value:**
  - **CIO & Central IT:** HECVAT 4 RFP Rubric and Central IT RACI matrix.
  - **CFO & Enrollment VP:** 5-Year TCO Model and 3-Year Modernization Memo.
