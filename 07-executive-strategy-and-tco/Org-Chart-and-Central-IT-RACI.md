# 8-FTE IR & Analytics Org Chart and Central IT RACI

- **Status:** Complete (Phase 7)

---

## 1. Proposed 8-FTE Organizational Structure

```text
Executive Director of Institutional Research, Data & Analytics (1 FTE)
├── Institutional Research & Compliance (3 FTE)
│   ├── Associate Director, Federal & State Reporting (IPEDS, ACTS, SLDS, CDS)
│   ├── Senior IR Analyst (Accreditation, Surveys, Program Review)
│   └── IR Research Analyst (Ad-hoc triage, NSC, Consortia)
├── Data Engineering & Lakehouse Platform (2 FTE)
│   ├── Lead Analytics Engineer (dbt Core, Dagster, CI/CD)
│   └── Data Platform & Integration Engineer (dlt/CDC, Postgres/MinIO, OpenMetadata)
└── BI, Governance & Decision Support (2 FTE)
    ├── Senior BI & Semantic Layer Developer (Superset, RLS, Small-Cell SQL)
    └── Data Governance & Enablement Specialist (Glossary, FERPA Tagging, Wiki.js, Intake)
```

---

## 2. Central IT vs. IR/Analytics RACI Matrix

| Capability / Decision | IR & Analytics | Central IT | Registrar / Functional Stewards | General Counsel / ISO |
| :--- | :---: | :---: | :---: | :---: |
| Transactional SIS/ERP Upgrades & Backups | C | **R / A** | C | I |
| Network, IdP/SSO & Cloud IAM Perimeter | C | **R / A** | I | C |
| Lakehouse ELT, dbt Models & Census Snapshots | **R / A** | C | C | I |
| Official Metric Definitions & Business Glossary | **R** | I | **A** | C |
| Federal/State Statutory Submissions (IPEDS/ACTS/SLDS) | **R / A** | I | C | C |
| FERPA/GLBA Security Policy & DUA Sign-Off | C | C | C | **R / A** |
| PostgreSQL RLS / `pgaudit` Custody & Quarterly Privilege Reviews | C | **R / A** | I | **A** |
| Formal Census Snapshot Restatement (`snapshot_version > 1`) | **R** | I | **A** (Dual Control) | I |
| Certified Executive BI Dashboards & Superset RLS | **R / A** | I | C | I |

### OpenMetadata Ownership & Stewardship Mapping (UT Austin IRUSP / U-M SPG 601.12 / EDUCAUSE)

- **Data Owners (`owners` = OpenMetadata `team`):** Functional Domain Steward Teams (`University_Registrar`, `Financial_Aid_Director`, `Provost_Academic_Affairs`, `CFO_Budget`, `IR_Director`, `CISO_Security`) are accountable for definitions, access approvals, and dual-axis classifications across domains, data products, schemas, tables, glossary terms, governed queries, charts, dashboards, and APIs.
- **Operational Data Stewards (`reviewers` = OpenMetadata `user`):** `ir_analyst` (`DataSteward` role) reviews Business Glossary definitions, CI parity checks, and dbt Data Quality results alongside the owning team.
- **Technical Custodians (Central IT & Analytics Engineering):** Implement and maintain owner-approved controls (PostgreSQL RLS, `pgaudit`, MinIO encryption/versioning, Caddy OIDC reverse proxy, and OpenMetadata tag sync).
- **Optional IR-Scoped Postgres ODS Mirror (`INGESTION_TARGET=postgres_ods`):** If an institution runs Server 1 PostgreSQL in production as a read-only local ODS mirror for vendor-outage continuity and point lookups, custody remains **joint** — IR & Analytics owns logical schemas, `dlt` extracts, and dbt syncs, while Central IT & CISO retain accountability for network isolation, TLS, automated backups, and quarterly `pg_roles`/`pgaudit` reviews (never creating an unmanaged shadow database).
