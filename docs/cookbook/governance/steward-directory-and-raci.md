# 8-FTE IR & Analytics Org Chart and Central IT RACI

Reference institutional staffing model and Central IT vs. IR/Analytics RACI ownership boundaries.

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
    └── Data Governance & Enablement Specialist (Glossary, FERPA Tagging, Zensical Cookbook, Intake)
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
| Optional Postgres ODS Infrastructure (Host, TLS, Backups, ERP Read-Replica Grants) | C | **R / A** | I | C |
| Optional Postgres ODS Official Data Schemas (`raw_<erp>`, `ods_audit`, `ods_conformed`, `dlt` Sync) | **R / A** | C | C | I |
| Formal Census Snapshot Restatement (`snapshot_version > 1`) | **R** | I | **A** (Dual Control) | I |
| Certified Executive BI Dashboards & Superset RLS | **R / A** | I | C | I |

### OpenMetadata Ownership & Stewardship Mapping (UT Austin IRUSP / U-M SPG 601.12 / EDUCAUSE)

- **Data Owners (`owners` = OpenMetadata `team`):** Functional Domain Steward Teams (`University_Registrar`, `Financial_Aid_Director`, `Provost_Academic_Affairs`, `CFO_Budget`, `IR_Director`, `CISO_Security`) are accountable for definitions, access approvals, and dual-axis classifications across domains, data products, schemas, tables, glossary terms, governed queries, charts, dashboards, and APIs.
- **Operational Data Stewards (`reviewers` = OpenMetadata `user`):** `ir_analyst` (`DataSteward` role) reviews Business Glossary definitions, CI parity checks, and dbt Data Quality results alongside the owning team.
- **Technical Custodians (Central IT & Analytics Engineering):** Implement and maintain owner-approved controls (PostgreSQL RLS, `pgaudit`, MinIO encryption/versioning, Caddy OIDC reverse proxy, and OpenMetadata tag sync).
- **Optional IR-Scoped Postgres ODS Mirror (`INGESTION_TARGET=postgres_ods`):** When an institution runs Server 1 PostgreSQL in production as a staged operational mirror for vendor-outage read continuity, PgBouncer point lookups, and RLS, custody is explicitly split across two non-overlapping boundaries (`01-oltp-olap-and-dba/sql/init_postgres_ods.sql`):
  - **Central IT (`central_it_dba` — Infrastructure Scope):** Owns the PostgreSQL host, TLS, automated backups (`offen/docker-volume-backup`), `pg_roles`/`pgaudit` reviews, PgBouncer, and read-only standby/Data Guard ERP replica connectivity (protecting source OLTP systems from contention).
  - **IR & Analytics (`role_ir_ods_owner` — Official Data Source Purview):** Owns `raw_<erp>` (single-row-per-key `dlt` mirror), `ods_audit.change_history` (server-side row-diff audit log), `ods_conformed` (IR-curated views), incremental `_dlt_load_id` promotion to Server 2 DuckDB/MinIO, and schema/data contracts.
  - **Read Consumers (`role_ods_reader` / Dean & Analyst RBAC):** Query strictly `ods_conformed` via PgBouncer (`:6432` + TLS + RLS), never `raw_<erp>` and never `BYPASSRLS`.
