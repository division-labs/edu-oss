# `edu-oss` Campus Cutover & Parallel-Run Reconciliation Runbook

> **Audience:** Institutional Research Directors, Analytics Engineers, Central IT / DBAs, and Domain Stewards  
> **Companion Documents:** [`README.md`](../README.md) · [`ROADMAP.md`](../ROADMAP.md) · [`docs/QUICKSTART.md`](./QUICKSTART.md) · [`docs/WALKTHROUGH.md`](./WALKTHROUGH.md) · [`docs/CERTIFIED-PLATFORMS.md`](./CERTIFIED-PLATFORMS.md) · [`01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md`](../01-oltp-olap-and-dba/ADR-001-Dual-Server-Lakehouse.md)

This runbook is the step-by-step **campus production cutover guide** for transitioning **`edu-oss`** from synthetic evaluation (`demo`) to live campus analytics (`sandbox` → `standup`/`production`):

1. Cleanly purge synthetic playground records (`make purge-synthetic`) and promote domain/TLS/OIDC/email configuration via `make transition-standup`.
2. Onboard institutional ERP/API/SFTP sources across Progressive Tiers 1–3 (`make init-campus`).
3. Validate a **2–4 week parallel shadow run** against legacy reports via `dbt-labs/audit_helper` (`make reconcile`).
4. Secure Domain Steward glossary sign-off, promote certified dashboards (`Sandbox` → `Department Verified` → `Institutionally Certified`), verify encrypted backups and atomic upgrade/rollback (`make restore-drill`, `make deploy-upgrade`), run the diamond & red-team gates (`make verify SUITE=diamond`, `make security REDTEAM=1`), and decommission legacy reports.

---

## 1. Environment Modes & Pre-Cutover Preflight

`edu-oss` enforces strict separation between synthetic evaluation data and live campus records via `EDUOSS_ENV`, `SOURCE_MODE`, and data-directory markers (`data/.synthetic_initialized` and `data/.campus_initialized`):

| `EDUOSS_ENV` | Intended Use | Ingress & Auth Behavior | Data & Secrets Rules |
| :--- | :--- | :--- | :--- |
| **`demo`** | Synthetic university demo (local workstation or remote evaluation VM via `make demo-up`) | `deploy/docker-compose.prod.yml` behind Caddy TLS (`:443`) + embedded Dex demo personas | Placeholder `.env.example` secrets and synthetic personas/tickets allowed. Blocked if `.campus_initialized` is present. |
| **`sandbox`** | Campus dev / migration sandbox connected to real or masked campus extracts (`SOURCE_MODE=campus`) | `deploy/docker-compose.prod.yml` behind Caddy + `oauth2-proxy` | Blocks `SOURCE_MODE=campus` until `make purge-synthetic` clears `.synthetic_initialized`. Demo SSO password bridges disabled. |
| **`production`** | Live institutional analytics and statutory reporting (`SOURCE_MODE=campus`) | Zero-trust Caddy (`:443` only) + `oauth2-proxy` + native campus OIDC (`https://`) | Rejects weak, placeholder, or `<12`-char secrets (`validate_env.py`). Skips demo users and synthetic tickets. |

*(Contributor note: `make demo-up DEV=1` overlays [`deploy/docker-compose.dev.yml`](../deploy/docker-compose.dev.yml) to mount local repository scripts read-only into `bootstrap` without rebuilding images. It is a contributor mount flag rather than an `EDUOSS_ENV` tier.)*

Before touching any database or source configuration, verify `.env` (or Docker `_FILE` secrets) and run the read-only diagnostic:

```bash
make validate-env
make doctor          # Add --json for structured CI/change-ticket evidence
```

Ensure `EDUOSS_ENV=production` configures:
- Strong, unique secrets (`>= 12` characters) for `SIS_POSTGRES_PASSWORD`, `MINIO_ROOT_PASSWORD`, `SUPERSET_SECRET_KEY`, `SUPERSET_PASSWORD`, `FRAPPE_PASSWORD`, `OM_DB_PASSWORD`, `BACKUP_GPG_PASSPHRASE`, `OIDC_CLIENT_SECRET`, and `OAUTH2_PROXY_COOKIE_SECRET` (or `<KEY>_FILE` mounts).
- Campus identity provider settings: `OIDC_ISSUER_URL=https://...`, `OIDC_CLIENT_ID=...`, and verified IdP group mappings (`X-Auth-Request-Groups` → `X-Eduoss-Role` in [`deploy/Caddyfile`](../deploy/Caddyfile)).
- Public link parity variables when serving behind HTTPS ingress: `COOKBOOK_PUBLIC_URL`, `DAGSTER_PUBLIC_URL`, `OPENMETADATA_PUBLIC_URL`, `SUPERSET_PUBLIC_URL`, and `EDUAI_PUBLIC_URL`.

---

## 2. Clean Campus Cutover (`make purge-synthetic` → `make init-campus`)

When promoting a `demo` host to real institutional data (`EDUOSS_ENV=sandbox` or `production`, `SOURCE_MODE=campus`), never mix synthetic Faker students with campus PII.

### Step 1: Purge Synthetic Records Non-Destructively

Preview and execute `make purge-synthetic` ([`scripts/init_campus.py`](../scripts/init_campus.py)):

```bash
./.venv/bin/python scripts/init_campus.py --purge-synthetic --dry-run
make purge-synthetic
```

`make purge-synthetic`:
- Truncates synthetic Server 1 OLTP tables while keeping schema DDL, RBAC roles (`role_ir_analyst`), and RLS policies intact.
- Clears synthetic `data/*.duckdb`, MinIO synthetic objects, and demo Frappe Helpdesk tickets while preserving Domain Steward teams, SLAs, ticket types, KB articles, Kanban/PM workflows, Superset dashboards, and OpenMetadata governance tags.
- Removes `data/.synthetic_initialized` and stamps `data/.campus_initialized` (after which `validate_env.py` blocks `SOURCE_MODE=synthetic` to protect live campus records).

### Step 2: Choose Your Campus Topology & Progressive Tier 1 → Tier 3 Onboarding

`edu-oss` sits **downstream** of your campus System of Record (never replacing your ERP). Choose the ingestion path that matches your starting environment:

| Campus Starting Topology | Upstream Source (`SOURCE_ERP` / `CAMPUS_SQL_DIALECT`) | Recommended `INGESTION_TARGET` | Why It Fits |
| :--- | :--- | :--- | :--- |
| **Direct ERP Reporting Standby** *(PeopleSoft Oracle/MSSQL, Banner Oracle, Jenzabar MSSQL)* | Read-only ERP standby (`oracle` or `mssql`) | `postgres_ods` *(recommended default)* | Keeps bundled ERP database strictly inside transactional licensing (avoiding Oracle ASFU reporting audits), blends Canvas/Slate/NSC safely, and adds `ods_audit.change_history` + RLS |
| **Existing On-Prem Reporting ODS** *(Shadow-First Migration off SQL Server / Oracle ODS)* | Existing campus ODS tables/views (`mssql` or `oracle`) | `lakehouse` *(or `postgres_ods` if retiring legacy ODS)* | Lowest-friction Day-1 shadow validation (`make reconcile` to `0` variance) before switching direct extracts to the ERP standby |
| **SaaS-Only ERP** *(Workday Student RaaS, Ethos-only Colleague, Populi CSV)* | REST API / SFTP extracts (`ethos` or `csv`) | `postgres_ods` *(or `lakehouse` for minimal RAM)* | Provides an IR-owned longitudinal relational mirror and point-in-time census history |
| **Brownfield / Modular Coexistence** *(Campus already funds Power BI A5, Tableau, or ServiceNow)* | Any ERP standby, ODS, or API source above | `postgres_ods` *(or `lakehouse`)* | Adopt the governed ODS, dbt warehouse, OpenMetadata lineage, and statutory exports alongside existing campus BI or ITSM tools |

> **Historical Census Backfill Note:** For Day-1 IPEDS 6-Year Graduation (`GR`), multi-year retention trends, and SEM forecasts, plan to preserve and load 6–10 years of prior frozen census tables alongside live overnight deltas so historical cohorts remain continuous during cutover.

Run the interactive or non-interactive onboarding wizard ([`scripts/init_campus.py`](../scripts/init_campus.py)) to configure `.env` and validate institutional crosswalks:

```bash
make init-campus
# Example non-interactive Tier 1 Banner onboarding:
# ./.venv/bin/python scripts/init_campus.py --non-interactive --erp banner \
#   --target lakehouse --tier 1 --unitid 123456 --opeid 00123400 \
#   --institution-code CAMP_MAIN --campus-name "Main Campus" --write-env --update-unitid
```

- **Tier 1 (Census & Statutory Core):** Academic calendar (`seed_term_calendar_overrides.csv`), institutional crosswalks (`seed_campuses.csv`, `seed_program_plan_crosswalk.csv`, `seed_fte_rules.csv`, `seed_act_sat_concordance.csv`), and core student/enrollment entities for Census Headcount, SCH, FTE Reconciliation, State SLDS, and IPEDS EF.
- **Tier 2 (Completions, Transfer & Faculty/HR):** Degree completions, transfer credit mobility, faculty appointments/workload, student cohorts, holds, and advisor assignments.
- **Tier 3 (NTR, CRM, LMS & Outcomes):** Bursar NTR (`seed_charge_codes.csv`, `seed_tuition_rates.csv`), pre-college test superscoring, space utilization, housing, Slate/Common App CRM, Canvas LMS, NSC StudentTracker 3.0, CAE VSE, and NACE Career Outcomes.

Confirm source-protection settings in `.env`:
- `SOURCE_MODE=campus` and `SOURCE_ERP` in `{banner, ethos, peoplesoft, jenzabar, csv}`.
- `INGESTION_TARGET=lakehouse` (direct to Server 2 DuckDB/MinIO) or `postgres_ods` (optional read-only Server 1 IR ODS mirror with `ods_audit.change_history` triggers and weekly PK soft-delete reconciliation).
- `CAMPUS_SQL_WORKERS=1`, `CAMPUS_SQL_CHUNK_SIZE=10000`, and `EDUOSS_PEAK_BLACKOUT_WINDOWS` protecting live ERP registration hours (targeting `01:00–03:30 AM` batch settle).

### Step 3: Start Unified Runtime & Validate Bronze Contracts

```bash
make prod-up
# Optional browser DBM (/dba/) or remote IDE (/ide/):
# docker compose -f deploy/docker-compose.prod.yml --profile admin --profile ide up -d --build
make bronze-contract-check
make dbt-build
make doctor
```

---

## 3. 2–4 Week Shadow Parallel-Run & `dbt-audit-helper` Reconciliation

Before retiring any legacy ERP/ODS report, run `edu-oss` in **parallel shadow mode** alongside your incumbent reporting system for **2–4 weeks** (covering at least one weekly/milestone snapshot cycle and ideally an official census or EOT freeze).

### Step 1: Load Legacy Snapshot Baseline

Stage read-only comparison tables from your legacy ODS/reporting extract into a DuckDB schema (for example `legacy_ods.mart_census_control_totals`, `legacy_ods.mart_ipeds_retention`, `legacy_ods.mart_net_tuition_aid`) with aligned column names.

### Step 2: Execute Automated `dbt-audit-helper` Operations

Run the suite via `make reconcile` or target a specific mart with `fail_on_variance: true`:

```bash
# Baseline / all-mart reconciliation across mart_census_control_totals, mart_ipeds_retention, mart_net_tuition_aid
cd 02-elt-and-orchestration/university_analytics
../../.venv/bin/dbt deps
../../.venv/bin/dbt run-operation compare_all_shadow_marts --args '{"legacy_schema": "legacy_ods", "fail_on_variance": false}'

# Strict single-mart gate (exits non-zero on any row or column mismatch)
../../.venv/bin/dbt run-operation compare_census_totals --args '{"legacy_relation": "legacy_ods.mart_census_control_totals", "fail_on_variance": true}'

# Compile detailed row-level classification SQL for variance drill-down
../../.venv/bin/dbt compile --select reconcile_census_control_totals --vars '{"legacy_schema": "legacy_ods"}'
```

### Step 3: Triage & Resolve Variances

Track every unexplained delta as an `HD Ticket` on **`Frappe Kanban`** (`/kanban/`, `Open → In Progress → QA → Closed`):

| Variance Pattern | Common Root Cause | Resolution Action |
| :--- | :--- | :--- |
| Headcount delta by campus | Legacy query sums class campus rather than `student_campus_code` | Reconcile against Glossary variants (`headcount_by_student_campus` vs. `sch_by_class_campus`) and document in Steward ticket |
| Unmapped program/CIP | New campus academic plan missing from `seed_program_plan_crosswalk.csv` | Inspect `quarantine_unmapped_programs`, update crosswalk seed with effective term, and re-run `make dbt-build` |
| Post-EOT grade difference | Legacy report overwrites `final_grade` in place | Confirm `amended_grade` / `amended_grade_by` preserves immutable `'eot'` snapshot semantics per `ADR-001` |
| Missing/drifted Bronze column | Upstream ERP table/API change | Run `make bronze-contract-check`, update `models/adapters/<erp>/`, and verify `dbt build` |

**Parallel-Run Exit Gate:** Achieve **zero unexplained row or column variance** (`PASS: Zero row or column variance`) across consecutive nightly runs during the 2–4 week shadow window.

---

## 4. Domain Steward Glossary Sign-Off

Every certified institutional metric requires formal sign-off from its canonical Domain Steward team in **OpenMetadata** and **Frappe Helpdesk**:

1. **Review Lineage, Tags & Quality Tests in OpenMetadata:**
   - Verify end-to-end column lineage from `raw_<erp>` → `models/adapters/<erp>/` → `main_silver*` → `main_gold` / `main_semantic` → Superset charts.
   - Confirm independent classification tags (`L1_Public`–`L4_Restricted` Sensitivity and `T1_Non_FERPA`–`T4_FERPA_Record` FERPA) and verify `L3`/`L4` assets are absent from `university_lakehouse_bi.duckdb` and EduAI (`make doctor`).
   - Confirm `higher_ed_business_glossary.yaml` variants, formulas, and snapshot rules (`census`, `midterm`, `eot`) reflect campus policy.
2. **Record Formal Sign-Off in Frappe Helpdesk:**
   - Create a **Steward Sign-Off** `HD Ticket` (attaching `make reconcile` output and OpenMetadata glossary links) routed to the owning Domain Steward team (`University_Registrar`, `Financial_Aid_Director`, `IR_Director`, `Provost_Academic_Affairs`, `CFO_Budget`, or `CISO_Security`) with `ir_analyst` as operational reviewer.
   - Advance the ticket through **`Open → In Progress → QA → Closed`** on `Frappe Kanban` (`/kanban/`) so sign-off provenance is auditable.

---

## 5. Dashboard Promotion (`Sandbox` → `Institutionally Certified`)

Follow the 3-Tier BI Certification Ladder ([`04-bi-and-analytics/Campus-Data-Literacy-Guide.md`](../04-bi-and-analytics/Campus-Data-Literacy-Guide.md)) before exposing any new or parallel-run visualization to campus leadership:

| Certification Tier | Criteria & Required Controls |
| :--- | :--- |
| **`Sandbox`** | Exploratory Superset SQL Lab saved queries (`[Sandbox]` prefix) or **EduAI** Sandbox drafts (`:8502`). Not approved for external or executive decisions; subject to 90-day stale sandbox cleanup (`make audit`). |
| **`Department Verified`** | Reviewed by a unit analyst for operational workflows; draws from `L1`/`L2` `university_lakehouse_bi.duckdb` (`snapshot_type = 'census'`) and includes explicit cohort `n` denominators. |
| **`Institutionally Certified`** | Sourced exclusively from certified Gold/Semantic IR marts, reconciled with the Business Glossary (`make reconcile` = 0 variance), enforces `n < 10` primary + complementary FERPA suppression (`macros/ferpa_suppression.sql`), passes Superset RLS (`provost_user` vs. `dean_eng_user`), meets WCAG 2.1 AA / Okabe-Ito colorblind-safe standards with accessible summary tables, carries Domain Steward sign-off, and displays the `Institutionally Certified` badge in Superset & OpenMetadata. |

To promote a validated query or chart:
1. Click **Submit for verification** in **EduAI** (or open a `Dashboard Access or Bug` / `Ad-Hoc Data Request` ticket in Frappe Helpdesk) to create a `[Sandbox]` Saved Query in Superset SQL Lab and a Steward ticket.
2. Refine the chart slice against `main_gold` / `main_semantic` with `snapshot_type = 'census'`, verify `n < 10` suppression and Dean RLS scoping, and attach the chart to the certified dashboard (`eduoss-executive-command-center`).
3. Re-run `load_openmetadata_governance.py` (with `EDUOSS_ENV=production`) so OpenMetadata refreshes chart/dashboard lineage and certification metadata, then move the Steward ticket to **`Closed`**.

---

## 6. Production Backups, Compliance Audit & Legacy Report Decommission

### Step 1: Verify Encrypted Backups, Restore Drill & Live E2E Gate

```bash
make restore-drill          # Non-destructive restore from MinIO lakehouse-backups into temp volumes + RPO/RTO log
make audit       # Quarterly FERPA, pg_roles/pgaudit, stale Sandbox, EduAI & Verification Ledger report
make verify SUITE=diamond DIAMOND_MODE=standup BASE_URL=https://data.university.edu
make security REDTEAM=1 DIAMOND_MODE=standup BASE_URL=https://data.university.edu
make doctor                 # Final green preflight check
```

### Step 2: Decommission Legacy Reports

Once the 2–4 week parallel run has zero unexplained variances, Domain Stewards have signed off, and `make restore-drill`, `make verify SUITE=diamond`, `make security REDTEAM=1`, and `make doctor` pass:

1. **Freeze & Archive Legacy Outputs:** Export a final read-only legacy ODS snapshot archive (preserving historical audit provenance) and mark legacy BI workbooks/scheduled emails as `Archived — Superseded by EduOSS`.
2. **Redirect Campus Consumers:** Update portal bookmarks and announcement links to the Caddy HTTPS endpoints:
   - Certified BI Dashboards: `https://<host>/superset/dashboard/eduoss-executive-command-center/`
   - IR Data Cookbook & Glossary SOPs: `https://<host>/cookbook/`
   - Service Desk & Data Requests: `https://<host>/helpdesk/`
   - Governed Self-Service AI: `https://<host>/eduai/`
   - Analyst / DBA Web SQL: `https://<host>/dba/` (Tabularis Web, `--profile admin`)
3. **Revoke Legacy Ad-Hoc Replica Access:** Disable direct legacy reporting replica logins for ad-hoc BI tools so all campus analytics traffic runs through `edu-oss` Server 2 + PgBouncer RBAC (`role_ir_analyst`, `NOBYPASSRLS`).

---

## 7. Rollback & Atomic Upgrade Procedure

Because `edu-oss` operates strictly as a read-only downstream analytical platform (Server 2) during the shadow run, campus ERP/ODS operations remain untouched. If a variance surfaces during parallel testing, pause legacy report retirement and log the delta on `Frappe Kanban` (`/kanban/`) without impacting transactional registration or billing.

For container image or configuration upgrades on an active host, use the atomic checkpoint & auto-rollback CLI ([`scripts/backup_rollback.py`](../scripts/backup_rollback.py)):

```bash
make deploy-upgrade UPGRADE_TAG=<target-tag>   # Checkpoints volumes/DuckDB and rolls back automatically on failure
make rollback CHECKPOINT=<checkpoint-id>       # Restores prior images, volumes, and DuckDB snapshots
```
