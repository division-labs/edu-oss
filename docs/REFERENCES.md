# Canonical References & Higher-Education Data Glossary

Source blueprint: [*EduOSS Playbook* (`edu-oss-playbook.pdf`)](../edu-oss-playbook.pdf).

---

## Core Management & Organizational Texts

1. **DeGrandis, D. (2022).** *Making Work Visible: Exposing Time Theft to Optimize Work & Flow* (2nd ed.). IT Revolution Press.
2. **Fournier, C. (2017).** *The Manager's Path: A Guide for Tech Leaders Navigating Growth and Change*. O'Reilly Media.
3. **Trinidad, J. E., San Andres, A. N., Garnace, P. L., & Guevarra, S. (2024).** Effective subunits in ineffective systems: Simultaneous tight and loose coupling in higher education data use. *Acta Sociologica*, 67(1), 50–65.
4. **Weick, K. E. (1976).** Educational Organizations as Loosely Coupled Systems. *Administrative Science Quarterly*, 21(1), 1–19.

## Database Systems & Lakehouse Foundations

5. **Armbrust, M., Ghodsi, A., Xin, R., & Zaharia, M. (2021).** Lakehouse: A New Generation of Open Platforms that Unify Data Warehousing and Advanced Analytics. *CIDR '21*.
6. **Dageville, B., Cruanes, T., Zukowski, M., et al. (2016).** The Snowflake Elastic Data Warehouse. *ACM SIGMOD '16*, 215–226.
7. **Stonebraker, M., Abadi, D. J., Batkin, A., et al. (2005).** C-Store: A Column-Oriented DBMS. *VLDB '05*, 553–564.

## Higher-Education Governance, Integrated Planning & IR Standards

8. **Association for Institutional Research (AIR). (2016).** *Statement of Aspirational Practice for Institutional Research*.
9. **EDUCAUSE. (2023).** *2023 EDUCAUSE Data Governance Action Plan*.
10. **EDUCAUSE. (2024).** *2024 EDUCAUSE Horizon Action Plan: Unified Data Models & EDUCAUSE Top 10 IT Issues*.
11. **EDUCAUSE. (2025).** *Higher Education Community Vendor Assessment Toolkit (HECVAT 4)*.
12. **Hinton, K. E. (2022).** *A Practical Guide to Strategic Planning in Higher Education* (2nd ed.). Society for College and University Planning (SCUP).
13. **National Association of College and University Business Officers (NACUBO).** *Financial Accounting and Reporting Manual (FARM)* & U.S. Department of Education, *34 CFR § 668.22* (Return of Title IV Funds / 60% R2T4).
14. **National Center for Education Statistics (NCES). (2026).** *IPEDS Data Collection Manuals and Admissions and Consumer Transparency Supplement (ACTS) Technical Specifications*.
15. **National Institute of Standards and Technology (NIST). (2023).** *NIST IR 8496 (Initial Public Draft): Data Classification Concepts and Methods* (multi-label independent regulatory & impact classification model).
16. **Pennsylvania State University.** *AD95: Information Assurance and IT Security* (Low / Moderate / High / Restricted classification scale).
17. **Salem, D., Itani, H., & El-Hajj, A. (2020).** A Guide for Optimizing Resource Allocation: Link Assessment, Strategic Planning, and Budgeting to Achieve Institutional Effectiveness. *Planning for Higher Education Journal*, 48(2). SCUP.
18. **Society for College and University Planning (SCUP). (2024).** *Hallmarks of Integrated Planning* & *Integrated Planning Glossary*. Ann Arbor, MI: SCUP.
19. **U.S. Department of Education, Privacy Technical Assistance Center (PTAC) / Student Privacy Policy Office (SPPO). (2012, 2015, 2019).** *Data De-identification: An Overview of Basic Terms* (`34 CFR § 99.31(b)(1)`), *Guidance for Reasonable Methods and Written Agreements* (`34 CFR § 99.30`, `§ 99.31`, `§ 99.35`), and *Best Practices for Data Destruction* (March 2019; `34 CFR § 99.10(e)` pending-request hold & `§ 99.32(a)(2)` disclosure-log lifecycle).
20. **UC Office of the President / UC Berkeley.** *BFB IS-3: Electronic Information Security — P1–P4 Data Classification Standard* (FERPA P3 vs. GLBA/PHI P4 & directory opt-out escalation).
21. **University of Texas at Austin.** *Information Resources Use and Security Policy (IRUSP), Standard 9* (Published / Controlled / Confidential data classifications; Owner, Data Steward, and Technical Custodian roles).
22. **Federal Trade Commission (FTC).** *GLBA Standards for Safeguarding Customer Information*, `16 CFR § 314.4(c)(6)(i)–(ii)` (mandatory secure disposal of customer information within 2 years of last use absent legal/operational retention requirement and periodic retention-policy review).
23. **U.S. Department of Education.** *Title IV Record Retention and Examinations*, `34 CFR § 668.24(c)(1)(vii)`, `(e)(1)–(3)` (3-year post-award-year retention for Pell/FWS/FSEOG/TEACH/FISAP, 3-year post-last-attended award year for Direct Loans, graduation-rate documentation, and audit-resolution holds) & **U.S. Department of Health and Human Services**, *Common Rule IRB Records*, `45 CFR § 46.115(b)` (3-year post-completion research record floor).
24. **National Institute of Standards and Technology (NIST). (2025).** *NIST SP 800-88 Rev. 2: Guidelines for Media Sanitization* (September 2025, `doi:10.6028/NIST.SP.800-88r2` — Clear, Purge including Cryptographic Erase, Destroy, and sanitization verification).
25. **American Association of Collegiate Registrars and Admissions Officers (AACRAO).** *Retention of Records: Guide for Retention and Disposal of Student Records* (permanent academic history vs. scheduled disposal of unenrolled applicants and operational records; paired with `FRCP Rule 37(e)` routine disposition & Legal Hold controls).

---

## Key Acronym Quick Reference

| Acronym | Meaning |
| :--- | :--- |
| **3NF** | Third Normal Form (transactional ERP relational design) |
| **ACTS** | Admissions and Consumer Transparency Supplement (NCES/IPEDS) |
| **ADA / WCAG** | ADA Title II & WCAG 2.1 AA (target digital accessibility standard + summary-table fallbacks) |
| **ADR** | Architecture Decision Record |
| **CDC / WAL** | Change Data Capture / PostgreSQL Write-Ahead Log (`wal_level=logical`) |
| **CDS** | Common Data Set |
| **CIP** | Classification of Instructional Programs (6-digit NCES degree taxonomy) |
| **CRN** | Course Reference Number |
| **CUPA-HR** | College and University Professional Association for Human Resources |
| **DFW Rate** | Percentage of enrolled students earning D, F, or Withdraw |
| **DUA / FOIA** | Data Use Agreement / Freedom of Information Act & State Sunshine Laws |
| **EduAI** | Sensitivity-gated, role-scoped local Ollama Text-to-SQL assistant (`/eduai/`) |
| **FERPA / GLBA** | Family Educational Rights and Privacy Act / Gramm-Leach-Bliley Act |
| **FTE / FTFT** | Full-Time Equivalent / First-Time, Full-Time incoming cohort |
| **HECVAT 4** | Higher Education Community Vendor Assessment Toolkit v4 |
| **IP** | Integrated Planning (cross-unit mission, governance, budget, and assessment alignment; SCUP, 2024) |
| **IPEDS / NCES** | Integrated Postsecondary Education Data System / National Center for Education Statistics |
| **NSC / NSSE** | National Student Clearinghouse / National Survey of Student Engagement |
| **NTR** | Net Tuition Revenue |
| **OpenMetadata** | Open-source catalog (`/governance/`) for lineage, Business Glossary & `L1`–`L4` × `T1`–`T4` tags |
| **PBF / SLDS** | Performance-Based Funding / State Longitudinal Data System |
| **PgBouncer / PIDM** | PostgreSQL connection pooler / Personal Identification Master (Banner surrogate key) |
| **PII / RHI / PHI** | Personally Identifiable, Race/Ethnicity, and Protected Health Information |
| **PITR / WORM** | Point-in-Time Recovery / Write-Once-Read-Many immutable MinIO backup retention |
| **RBAC / RLS** | Role-Based Access Control / Row-Level Security |
| **SAI** | Student Aid Index (replaces EFC) |
| **SCD Type 2** | Slowly Changing Dimension Type 2 (historical census snapshots) |
| **SEM** | Strategic Enrollment Management |
| **Semantic Layer** | Governed `main_semantic` dbt views & glossary contracts enforcing census parity |
| **SLA / WIP** | Service Level Agreement / Work-In-Progress limit |
| **STEEP** | Social, Technological, Economic, Environmental, and Political environmental scanning |
| **Tabularis** | Role-isolated web SQL/DBM console (`/dba/`) |
| **TCO** | Total Cost of Ownership |
| **Zensical** | Static site generator powering the editable 5-tab EduOSS Cookbook (`/cookbook/`) |
