# ADR-001: Dual-Server OLTP / OLAP Lakehouse Architecture

- **Status:** Accepted
- **Date:** 2026-12-13
- **Phase / Week:** Phase 1 (Weeks 1–5)
- **Authors:** `edu-oss` Architecture & Institutional Research Engineering
- **Stakeholders:** CIO, Provost, CFO, Registrar, Information Security Officer

---

## 1. Context & Problem Statement

Running IPEDS, multi-year retention, and BI queries directly against transactional Student Information System (SIS) replicas creates lock contention during course registration while driving high commercial warehouse licensing costs.

## 2. Considered Options

1. **Option 1 (Selected): AI-Assisted Open-Source Dual-Server Lakehouse** — PostgreSQL 16 + PgBouncer (decoupled zero-license IR ODS mirror downstream of your campus ERP; simulates a 3NF SIS in demo mode only) + MinIO / Parquet / Apache Iceberg / DuckDB (OLAP).
2. **Option 2: Licensed On-Premises ERP Reporting ODS / Read Replica** — Monolithic Oracle or SQL Server Enterprise reporting replica coupled to vendor licensing and ERP upgrade cycles.
3. **Option 3: Managed Cloud Data Warehouse (Snowflake)** — Elastic commercial SaaS warehouse with recurring licensing and compute spend.

## 3. Architectural Decision & Trade-Offs

- **Workload Isolation & ERP Boundary:** `edu-oss` never replaces your campus System of Record (PeopleSoft, Banner, Colleague, Workday, or Jenzabar); bundled ERP Oracle/SQL Server databases stay strictly focused on live transactional operations. On Server 1 (`postgres_ods`), PostgreSQL 16 + PgBouncer hosts a decoupled, zero-license relational ODS copy (and simulates transactional 3NF SIS writes in `SOURCE_MODE=synthetic` demos) with declarative `term_code` partitioning, while analytical scans run on Server 2 (MinIO + Zstd Parquet/Iceberg + DuckDB — measured **30.8x faster** on 8-year DFW aggregation across 603k+ registrations, **15.9x** on-disk compression from `209.34 MB` Postgres partitions/indexes to `13.128 MB` Zstd Parquet, and **~324 MiB** total container RAM with **0 analytical blocks** on Server 1).
- **Default Campus Postgres ODS Mirror (`INGESTION_TARGET=postgres_ods`, `lakehouse` Optional Opt-Out), Cadence & Change Tracking (`sql/init_postgres_ods.sql`):** Extractions target a **Central IT read-only standby/reporting replica** (Oracle, SQL Server, or REST/SFTP) using sequential pacing (`CAMPUS_SQL_WORKERS=1`, `CAMPUS_SQL_CHUNK_SIZE=10000`) on an **overnight cadence (`01:00–03:30 AM`)** plus optional Add-Drop/Census-week Tier-1 intra-day deltas automatically skipped during `EDUOSS_PEAK_BLACKOUT_WINDOWS`. Landing into `postgres_ods` avoids Oracle restricted-use reporting license traps and SQL Server Enterprise ODS fees while blending ERP + Canvas + Slate + NSC + PowerFAIDS under IR governance: `raw_<erp>.*` stays single-row per natural key (`merge`), server-side PostgreSQL `AFTER` triggers inside `ods_audit.change_history` record every pre-census insert/update/delete (`old_row`/`new_row` JSONB), weekly PK-only reconciliation marks hard deletes, and `sync_postgres_ods_to_duckdb` propagates only new `_dlt_load_id` batches into Server 2 DuckDB. Campuses keeping an existing SQL Server/Oracle ODS or minimizing RAM can opt out via `INGESTION_TARGET=lakehouse`.
- **Immutable Snapshots & Blame Provenance:** OLTP `is_frozen` captures the Registrar census lock, `amended_grade` / `amended_grade_by` preserves post-EOT grade changes without mutating `'eot'` snapshots, and `source_user_id` / `created_by` / `updated_by` + `RANGE (event_ts)` CDC ledgers provide full provenance.
- **Why Postgres ODS + DuckDB/Parquet Instead of a Single Row-Store with Columnstore Indexes:** Many campuses achieve fast analytical scans inside a single relational warehouse (e.g., SQL Server Clustered Columnstore Indexes). Separating Server 1 (`postgres_ods`) from Server 2 (`MinIO Zstd Parquet + DuckDB`) adds three institutional guarantees a single row-store cannot match at zero license cost: (1) **physical FERPA perimeter isolation** — `university_lakehouse_bi.duckdb` (`L1`/`L2`-only) is a separate read-only file physically stripped of `L3`/`L4` SSN/FinAid tables rather than relying solely on view permissions; (2) **immutable open-format time-travel & exit portability** — versioned Parquet files in MinIO WORM buckets preserve statutory census archives and migrate to Snowflake/Fabric/Databricks later with `$0` extraction lock-in; and (3) **zero enterprise paywall** — vectorized columnar scans and zero-copy Arrow handoff to Python/XGBoost/IPEDS exporters require no SQL Server Enterprise or Oracle Partitioning/Compression licenses.
- **Trade-Offs:** Requires explicit `dlt` / CDC sync discipline and Iceberg compaction hygiene, which are automated in Phase 2 via Dagster.

## 4. Security & FERPA Controls

- PostgreSQL RBAC & Row-Level Security (`role_ir_admin`, `role_dean_engineering`, `role_finaid_analyst`) with `security_invoker = true` on `*_vw` views, verified via `pytest` (`tests/test_rls_isolation.py`).
- Dynamic masking / hash isolation for `ssn_hash` and `sis_financial_aid_awards` (all privileges revoked from deans and `PUBLIC`).
- `wal_level=logical` for non-intrusive Change Data Capture.

## 5. FinOps & Operational Readiness Checklist

- [x] Query statement timeouts and role boundaries defined (`sql/rls_policies.sql`)
- [x] PgBouncer connection pooling (`:6432`) and registration-burst autovacuum thresholds tuned (`docker-compose.yml`)
- [x] Phased Docker Compose profiles (`--profile phase1`) sized for local/low-cost compute
- [x] Partition pruning enforced on `(term_code, college_code)` Parquet exports and declarative OLTP `term_code` partitions
- [x] Iceberg compaction & snapshot-expiration policy documented (`benchmarks.md`)
- [x] Automated encrypted volume/DB backups (`offen/docker-volume-backup` → MinIO `lakehouse-backups`), non-destructive restore drill (`make restore-drill`), and `make doctor` operational preflight configured for production deployment (`deploy/docker-compose.prod.yml`)

## 6. References

- Stonebraker et al. (2005), *C-Store: A Column-Oriented DBMS*
- Armbrust et al. (2021), *Lakehouse: A New Generation of Open Platforms*
- Dageville et al. (2016), *The Snowflake Elastic Data Warehouse*
- Internal benchmark evidence: [`benchmarks.md`](./benchmarks.md)
