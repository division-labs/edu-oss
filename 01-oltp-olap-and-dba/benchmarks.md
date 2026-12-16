# Phase 1 Benchmarks: OLTP Isolation vs. Columnar OLAP

> Measured against the live Phase 1 Docker Compose stack (`postgres:16-alpine`, `edoburu/pgbouncer:latest`, `cgr.dev/chainguard/minio:latest`, DuckDB `2.0.1`) using [`scripts/export_and_benchmark.py`](./scripts/export_and_benchmark.py) on the `--scale full` (`seed=42`) dataset.

## Environment & Dataset Summary

- **Dataset Scale (`--scale full`):** 120,593 persons (100k base + Common App surge) | 119,393 apps | 169,271 term records | 12,000 class sections | 603,181 registrations (772,452 total exported rows) across 16 terms (`20183`–`20261`, 8 years)
- **Server 1 (OLTP):** PostgreSQL 16 (row-oriented B-Tree, declarative `term_code` partitions, PgBouncer `:6432`)
- **Server 2 (OLAP):** MinIO (`lakehouse-bronze`) + Zstandard-compressed Parquet sorted by `(term_code, college_code)` + DuckDB `2.0.1` (`httpfs`)

---

## Workload A: OLTP Registration Burst (via PgBouncer)

- **Scenario:** 200 concurrent `UPDATE` operations (8 worker threads) against `sis_student_registrations` via PgBouncer (`:6432`) while analytical scans remain isolated on Server 2.

| Metric | Target | Observed (`--scale full`) | Notes |
| :--- | :--- | :--- | :--- |
| **p50 Latency (ms)** | — | **11.28 ms** | Includes per-op PgBouncer checkout over localhost |
| **p95 Latency (ms)** | < 10 ms (pooled persistent conn) | **13.65 ms** | Consistent sub-15ms p95 at 603k+ registration rows |
| **p99 Latency (ms)** | — | **18.29 ms** | |
| **Lock Contention / Waits** | 0 analytical blocks | **0 analytical blocks** | Analytical scans never touch Server 1 |

---

## Workload B: 8-Year Multi-Year Cohort & DFW Aggregation

- **Scenario:** Disaggregated 8-year DFW rate aggregation (`GROUP BY term_code, college_code`, 80 output groups) across all 16 terms (603,181 registration rows).

| Metric | Server 1 (Postgres Row-Store) | Server 2 (MinIO Parquet + DuckDB) | Speedup / Ratio |
| :--- | :--- | :--- | :--- |
| **Total Query Time (ms)** | **150.48 ms** | **4.88 ms** | **30.8x faster** |
| **Execution / Buffers** | `142.262 ms` (`shared hit=2490 read=16`) | Columnar S3 Parquet scan | Zero OLTP buffer pressure |
| **On-Disk Footprint (MB)** | **209.34 MB** (`164.98` regs + `44.36` term; `494.26 MB` total DB) | **13.128 MB** (Zstd Parquet, `772,452` rows) | **15.9x compression** |

---

## Container Memory & Query Assessment Stats

| Component | Resident Memory (`docker stats`) | Notes |
| :--- | :--- | :--- |
| **`eduoss-sis-postgres`** | **209.3 MiB** (`2.64%` of 7.74 GiB) | Shared buffers + 16 declarative `term_code` partitions |
| **`eduoss-sis-pgbouncer`** | **7.72 MiB** (`0.10%`) | Transaction-mode connection pool (`:6432`) |
| **`eduoss-minio`** | **107.1 MiB** (`1.35%`) | S3 object store (`lakehouse-bronze`/`silver`/`gold`) |
| **Total Phase 1 Stack** | **~324 MiB** | Fits comfortably inside an 8 GiB Colima VM |

---

## Iceberg Hygiene & `EXPLAIN (ANALYZE, BUFFERS)` Evidence

- **Compaction & Snapshot Expiration Policy:** Compact small Parquet/Iceberg files per `term_code` partition into 128–256 MB target files and expire snapshots older than 30 days (retaining tagged statutory `'census'`, `'midterm'`, and `'eot'` snapshots indefinitely).
- **Server 1 `EXPLAIN (ANALYZE, BUFFERS)` Tail:**
  - `Buffers: shared hit=2490 read=16`
  - `Planning Time: 4.677 ms`
  - `Execution Time: 142.262 ms`
