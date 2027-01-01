---
brief: 15-point HECVAT 4.1.6 self-hosted security, privacy, and local-AI evaluation
  rubric for campus procurement and InfoSec review.
owner: CISO Security, Procurement & Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: annual
rag_eligible: true
---

# 15-Point HECVAT 4 Vendor Assessment & RFP Rubric

> **Reference Standard:** EDUCAUSE Higher Education Community Vendor Assessment Toolkit (HECVAT 4, 2025)  
> **Audience:** Procurement, CISO, CIO, Institutional Research, General Counsel  
> **Usage:** Reference evaluation template — populate vendor evidence, reviewers, and sign-off dates per procurement

## 15-Point HECVAT 4 Evaluation Matrix

| # | Evaluation Criterion | HECVAT 4 Domain | Weight | Pass / Disqualifier Threshold |
| :---: | :--- | :--- | :---: | :--- |
| 1 | FERPA & GLBA Safeguards Rule Compliance | Privacy / Compliance | 12% | Must sign FERPA/GLBA addendum (mandatory for Title IV aid data) |
| 2 | Encryption in Transit & at Rest (Customer-Managed Keys) | Information Security | 8% | TLS 1.3 + AES-256 minimum; CMK supported for `L4_Restricted` PII |
| 3 | SSO / SAML 2.0 / OIDC & RBAC/RLS Support | Identity & Access | 8% | Campus IdP integration included at base tier (no SSO tax) |
| 4 | SOC 2 Type II / ISO 27001 Attestation | Third-Party Assurance | 8% | Current annual report (< 12 months) with zero unresolved critical findings |
| 5 | AI/ML Training Opt-Out & Prompt Data Minimization | AI Governance | 8% | Institutional data never trains external models, zero external or model-memory prompt retention (`AISC-01*`, `AISC-02*`, `DPAI-02*`), and campus-local audit logs redact or hash sensitive prompts (`AISC-03*`, `AISC-04`, `AAAI-11*`, `DRPV-06`) |
| 6 | AI Output Auditability & Hallucination Guardrails | AI Governance | 6% | Citations/SQL provenance required; metadata-only schema access |
| 7 | Open Data Portability & Exit Extraction (Parquet/SQL) | Architecture / Exit | 8% | Zero punitive egress fees; bulk Parquet/CSV/SQL export documented |
| 8 | API Rate Limits & CDC / Incremental Export Support | Integration | 6% | Documented REST/GraphQL pagination + incremental `updated_at` / CDC |
| 9 | WCAG 2.1 AA Accessibility Compliance (VPAT) | Accessibility | 8% | Current VPAT 2.4+ required (ADA Title II compliance) |
| 10 | Incident Notification & Breach SLA | Operations | 6% | ≤ 24–72 hr breach notification to CISO + forensic log access |
| 11 | Multi-Tenant Data Isolation & Residency | Cloud Infrastructure | 6% | US-region storage guaranteed; tenant-isolated encryption keys |
| 12 | Backup, RPO/RTO & Immutable Snapshot Support | Business Continuity | 4% | RPO ≤ 24 hrs, RTO ≤ 4 hrs; immutable off-site backups |
| 13 | Transparent Compute / FinOps Metering & Caps | Financial Governance | 4% | Hard spend caps & automated usage alerts without service lockouts |
| 14 | Sandbox / Dev-Test Environment Parity | SDLC | 4% | Dedicated non-prod sandbox with synthetic/masked data support |
| 15 | Higher-Ed References & Support Tier SLAs | Vendor Viability | 4% | 3+ R1/R2 higher-ed references; ≤ 4 hr P1/P2 response SLA |
