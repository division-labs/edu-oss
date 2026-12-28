---
brief: ADR-001 documenting the dual-server PostgreSQL ODS and DuckDB/MinIO lakehouse
  separation with read-only BI snapshots.
owner: edu-oss Architecture & Institutional Research Engineering
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: annual
---

# ADR-001: Dual-Server OLTP / OLAP Lakehouse Architecture

> **Status:** Accepted  
> **Authors:** `edu-oss` Architecture & Institutional Research Engineering  
> **Stakeholders:** CIO, Provost, CFO, Registrar, Information Security Officer

## 1. Context & Problem Statement

Running IPEDS statutory extracts, multi-year cohort retention models, and executive BI dashboards directly against transactional Student Information System (SIS) replicas creates three recurring operational risks for higher-education institutions:

- **Registration & Grading Lock Contention:** Heavy analytical scans compete for I/O and memory with live student registration, add/drop, and final grade posting on the transactional OLTP server.
- **Commercial Warehouse Cost Escalation:** Managed cloud data warehouses introduce unpredictable consumption billing and egress fees that strain institutional IT and IR operating budgets.
- **Fragmented Spreadsheet Reporting:** Without an isolated, version-controlled analytical lakehouse, campus offices export ad-hoc CSVs from live SIS screens, producing irreconcilable headcount and tuition totals across leadership briefings.

## 2. Considered Options

1. **Option 1 (Selected): AI-Assisted Open-Source Dual-Server Lakehouse** — PostgreSQL 16 (OLTP) + MinIO / Parquet / Apache Iceberg / DuckDB (OLAP).
2. **Option 2: On-Premises Banner ODS / Read Replica** — Monolithic row-store reporting replica coupled to ERP upgrade cycles.
3. **Option 3: Managed Cloud Data Warehouse (Snowflake)** — Elastic commercial SaaS warehouse with recurring licensing and compute spend.

## 3. Architectural Decision & Trade-Offs

- **Workload Isolation:** Transactional SIS writes (`sis_student_registrations`, `sis_financial_aid_awards`, `sis_student_program_plan_stack`) stay on Server 1 behind PgBouncer (`:6432`) with declarative `term_code` partitioning, while analytical scans run on Server 2 (MinIO + Zstd Parquet/Iceberg + DuckDB — measured **30.8x faster** on 8-year DFW aggregation across 603k+ registrations, **15.9x** on-disk compression from `209.34 MB` Postgres partitions/indexes to `13.128 MB` Zstd Parquet, and **~324 MiB** total container RAM with **0 analytical blocks** on Server 1).
- **Default Campus Postgres ODS Mirror (`INGESTION_TARGET=postgres_ods`, `lakehouse` Optional Opt-Out), Cadence & Change Tracking (`sql/init_postgres_ods.sql`):** Extractions target a **Central IT read-only standby/reporting replica** using sequential pacing (`CAMPUS_SQL_WORKERS=1`, `CAMPUS_SQL_CHUNK_SIZE=10000`) on an **overnight cadence (`01:00–03:30 AM`)** plus optional Add-Drop/Census-week Tier-1 intra-day deltas automatically skipped during `EDUOSS_PEAK_BLACKOUT_WINDOWS`. Keeping `raw_<erp>.*` single-row per natural key (`merge`) avoids join fanout across dbt ERP adapters while server-side PostgreSQL `AFTER` triggers inside `ods_audit.change_history` record every pre-census insert/update/delete (`old_row`/`new_row` JSONB), weekly PK-only reconciliation marks hard deletes, and `sync_postgres_ods_to_duckdb` propagates only new `_dlt_load_id` batches into Server 2 DuckDB.
- **Immutable Snapshots & Blame Provenance:** OLTP `is_frozen` captures the Registrar census lock, `amended_grade` / `amended_grade_by` preserves post-EOT grade changes without mutating `'eot'` snapshots, and `source_user_id` / `created_by` / `updated_by` + `RANGE (event_ts)` CDC ledgers provide full provenance.
- **Trade-Offs:** Requires explicit `dlt` / CDC sync discipline and Iceberg compaction hygiene, which are automated in Phase 2 via Dagster.

## 4. Security & FERPA Controls

- PostgreSQL RBAC & Row-Level Security (`role_ir_admin`, `role_dean_engineering`, `role_finaid_analyst`) with `security_invoker = true` on `*_vw` views, verified via `pytest` (`tests/test_rls_isolation.py`).
- Dynamic masking / hash isolation for `ssn_hash` and `sis_financial_aid_awards` (all privileges revoked from deans and `PUBLIC`).
- `wal_level=logical` for non-intrusive Change Data Capture.

## 5. FinOps & Operational Readiness Checklist

- [x] Query statement timeouts and role boundaries defined (`sql/rls_policies.sql`)
- [x] PgBouncer connection pooling (`:6432`) and registration-burst autovacuum thresholds tuned (`deploy/docker-compose.prod.yml`)
- [x] Unified Docker Compose profiles (`deploy/docker-compose.prod.yml`) sized for local and production compute
- [x] Partition pruning enforced on `(term_code, college_code)` Parquet exports and declarative OLTP `term_code` partitions
- [x] Iceberg compaction & snapshot-expiration policy documented (`benchmarks.md`)
- [x] Automated encrypted volume/DB backups (`offen/docker-volume-backup` → MinIO `lakehouse-backups`), non-destructive restore drill (`make restore-drill`), and `make doctor` operational preflight configured for production deployment (`deploy/docker-compose.prod.yml`)

## 6. References

- Stonebraker et al. (2005), *C-Store: A Column-Oriented DBMS*
- Armbrust et al. (2021), *Lakehouse: A New Generation of Open Platforms*
- Dageville et al. (2016), *The Snowflake Elastic Data Warehouse*
- Internal benchmark evidence: `01-oltp-olap-and-dba/benchmarks.md`
