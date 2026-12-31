# 15-Point HECVAT 4 Vendor Assessment & RFP Rubric

- **Reference Standard:** [EDUCAUSE Higher Education Community Vendor Assessment Toolkit (HECVAT 4 / v4.1.6)](https://www.educause.edu/higher-education-community-vendor-assessment-toolkit) — download the official `hecvat416.xlsx` directly from EDUCAUSE (see [`README.md`](./README.md#official-external-templates--standards) for all official external templates & standards).
- **Status:** Self-Hosted Reference Evaluation Template (Phase 7 — `edu-oss` is a self-hosted open-source reference platform rather than a commercial SaaS product; populate institutional reviewers & sign-off dates per procurement or Central IT review).

> **One-Line Local-AI Proof for Campus InfoSec (HECVAT 4.1.6 `AI` & `DPAI`):** Every EduAI model (defaulting to Google Gemma 4 via local Ollama on the same campus host) runs 100% locally with zero outbound internet egress and sees only role-scoped schema metadata and glossary definitions for certified aggregate tables — never individual-level student records or raw query rows.
> - **Network Isolation Proof:** `eduai`, `ollama`, and `ollama-decider` attach exclusively to `eduoss_data_internal` (`internal: true`) in [`deploy/docker-compose.prod.yml`](../deploy/docker-compose.prod.yml); even [`deploy/docker-compose.egress.yml`](../deploy/docker-compose.egress.yml) only grants outbound egress to Dagster ELT workers.
> - **Data Boundary & Guardrail Proof:** Metadata-only prompting, read-only BI DuckDB mount (`data/bi/`), `sqlglot` AST allowlist, role-scoped RLS, `n < 10` FERPA small-cell suppression, and tamper-evident audit logging in [`04-bi-and-analytics/ai_assistant/eduai_engine.py`](../04-bi-and-analytics/ai_assistant/eduai_engine.py), [`04-bi-and-analytics/ai_assistant/web_app.py`](../04-bi-and-analytics/ai_assistant/web_app.py) (`EDUOSS_EDUAI_ENABLED` incident kill switch for `AIGN-02`/`AIPL-03`/`AIPL-04`), and [`04-bi-and-analytics/tests/test_eduai_guardrails.py`](../04-bi-and-analytics/tests/test_eduai_guardrails.py).

## HECVAT 4.1.6 Self-Hosted Applicability Crosswalk (`START HERE` Scoping)

When evaluating `edu-oss` as a campus-operated virtual appliance (`REQU-01 = No`, `REQU-02 = Yes`, `REQU-03 = No`, `REQU-04 = Yes`, `REQU-05 = No`, `REQU-06 = No`, `REQU-07 = Yes`, `REQU-08 = Yes`), the following HECVAT 4.1.6 question families apply directly:

| HECVAT 4.1.6 Tab / Family | Scope | Primary `edu-oss` Proof Artifacts |
| :--- | :--- | :--- |
| Case-Specific (`OPEM-01..10`) | On-premises / virtual appliance RBAC, zero vendor remote access, architecture diagrams, monitoring | [`deploy/docker-compose.prod.yml`](../deploy/docker-compose.prod.yml), [`01-oltp-olap-and-dba/sql/rls_policies.sql`](../01-oltp-olap-and-dba/sql/rls_policies.sql), `/metrics`, [`scripts/doctor.py`](../scripts/doctor.py) |
| AI (`AIQU`, `AIGN`, `AIPL`, `AISC`, `AIML`, `AILM`) & Privacy (`DPAI`) | Local LLM/ML governance, tenant/role kill switch, zero external/model prompt retention (`AISC-01*`, `AISC-02*`, `DPAI-02*`), tamper-evident campus audit logging with sensitive-input redaction (`AISC-03*`, `AISC-04`, `AAAI-11*`, `DRPV-06`), fairness & bias auditing | [`eduai_engine.py`](../04-bi-and-analytics/ai_assistant/eduai_engine.py), [`audit_ledger.py`](../04-bi-and-analytics/ai_assistant/audit_ledger.py) (`EDUOSS_AI_PROMPT_RETENTION`), [`web_app.py`](../04-bi-and-analytics/ai_assistant/web_app.py) (`EDUOSS_EDUAI_ENABLED`), [`gateway_dfw_xgboost.py`](../04-bi-and-analytics/ml/gateway_dfw_xgboost.py), [`eval_eduai_benchmark.py`](../scripts/eval_eduai_benchmark.py) |
| Product (`AAAI`, `DATA`) | OIDC SSO, MFA claims, RBAC/RLS, encryption, backup/restore & data isolation | [`deploy/Caddyfile`](../deploy/Caddyfile), [`scripts/validate_env.py`](../scripts/validate_env.py), [`scripts/runtime_secrets.py`](../scripts/runtime_secrets.py), [`scripts/backup_rollback.py`](../scripts/backup_rollback.py), [`scripts/restore_drill.sh`](../scripts/restore_drill.sh) |
| Infrastructure (`APPL`, `FIDP`, `VULN`) | Container hardening (`read_only`, `cap_drop: ALL`), internal network segmentation, CI SAST/CVE/SBOM | [`scripts/check_container_hardening.py`](../scripts/check_container_hardening.py), [`.github/workflows/dbt_ci.yml`](../.github/workflows/dbt_ci.yml), [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) |
| IT Accessibility (`ITAC-01..18`) | WCAG 2.1 AA palettes, labels, keyboard navigation & VPAT 2.5Rev alignment | [`README.md`](./README.md#official-external-templates--standards), [`test_superset_guardrails.py`](../04-bi-and-analytics/tests/test_superset_guardrails.py) |
| Privacy (`PRGN`, `PDAT`, `PRPO`, `DRPV`) | Independent Sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) tags, `n < 10` suppression, audit ledger | [`03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md`](../03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md), [`scripts/compliance_audit_report.py`](../scripts/compliance_audit_report.py) |

## 15-Point Weighted Comparison Rubric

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
