#!/usr/bin/env python3
"""Export term-partitioned Parquet to MinIO and benchmark OLTP vs. OLAP workloads."""

from __future__ import annotations

import io
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import psycopg2
import pyarrow as pa
import pyarrow.parquet as pq
from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from runtime_secrets import get_minio_client, get_minio_credentials, get_pg_connect_kwargs


def pg_conn(port: int | None = None) -> psycopg2.extensions.connection:
    """Open a Server 1 PostgreSQL connection using runtime secret resolution.

    Args:
        port: Optional TCP port override (e.g. ``6432`` for PgBouncer connection
            pooling vs. ``5432`` direct PostgreSQL).

    Returns:
        An open ``psycopg2`` connection configured with ``_FILE`` or env
        credentials via ``scripts/runtime_secrets.py``.
    """
    return psycopg2.connect(**get_pg_connect_kwargs(port=port))


def export_parquet_to_minio() -> dict[str, float]:
    """Export term-partitioned SIS views from PostgreSQL to MinIO as Zstd Parquet.

    Queries PostgreSQL relation sizes for storage comparison, then streams each
    distinct ``term_code`` partition from ``sis_student_term_record_vw`` and
    ``sis_student_registrations_vw`` into PyArrow columnar tables, compresses
    them in memory with Zstandard, and writes Hive-partitioned S3 keys
    (``sis/<table>/term_code=<term>/part-0.parquet``).

    Returns:
        Dictionary with ``pg_db_mb``, ``pg_regs_plus_term_mb``, ``parquet_mb``,
        and ``exported_rows`` benchmark metrics.
    """
    # Acquire a MinIO SDK client scoped to the least-privilege `bronze-writer` IAM user.
    client = get_minio_client("bronze-writer")
    bucket = os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze")
    # Create the Bronze landing bucket if this benchmark runs before `make minio-init`.
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    # Open direct OLTP PostgreSQL connection and initialize byte/row accumulators.
    conn = pg_conn()
    total_parquet_bytes = 0
    total_rows = 0
    # Stream term-partitioned views to Parquet inside a single cursor session.
    try:
        with conn.cursor() as cur:
            # Query PostgreSQL system catalogs (`pg_inherits`, `pg_total_relation_size`)
            # to sum disk footprint across all child partitions of `sis_student_registrations`.
            cur.execute(
                """
                SELECT
                    ROUND((SELECT SUM(pg_total_relation_size(inhrelid))
                           FROM pg_inherits WHERE inhparent = 'sis_student_registrations'::regclass) / 1048576.0, 2),
                    ROUND(pg_total_relation_size('sis_student_term_record') / 1048576.0, 2),
                    ROUND(pg_database_size('sis_oltp') / 1048576.0, 2);
                """
            )
            # Extract rounded PostgreSQL table and database MB metrics.
            if r_row := cur.fetchone():
                pg_regs_mb, pg_term_mb, pg_db_mb = [float(x or 0.0) for x in r_row]
            else:
                pg_regs_mb, pg_term_mb, pg_db_mb = 0.0, 0.0, 0.0

            # Export each view one term at a time so Hive-style directory partitioning
            # (`term_code=YYYYT/`) lets DuckDB prune partitions during Workload B.
            for view_name, prefix in [
                ("sis_student_term_record_vw", "sis_student_term_record"),
                ("sis_student_registrations_vw", "sis_student_registrations"),
            ]:
                # Discover every distinct `term_code` partition present in the OLTP view.
                cur.execute(f"SELECT DISTINCT term_code FROM {view_name} ORDER BY 1;")
                terms = [r[0] for r in cur.fetchall()]
                for tcode in terms:
                    # Sort by `college_code` before Parquet encoding so dictionary/RLE
                    # compression achieves maximum row-group compression ratios.
                    cur.execute(
                        f"SELECT * FROM {view_name} WHERE term_code = %s ORDER BY term_code, college_code;",
                        (tcode,),
                    )
                    # Fetch column headers and all rows for this term partition.
                    cols = [d[0] for d in (cur.description or ())]
                    rows = cur.fetchall()
                    if not rows:
                        continue
                    # Accumulate row count and pivot row tuples into columnar PyArrow table.
                    total_rows += len(rows)
                    # Pivot row tuples into columnar PyArrow arrays keyed by SQL column name.
                    table = pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)})
                    # Serialize Zstd-compressed Parquet into an in-memory byte buffer to
                    # avoid writing temporary files before streaming to MinIO S3.
                    buf = io.BytesIO()
                    pq.write_table(table, buf, compression="zstd")
                    data = buf.getvalue()
                    total_parquet_bytes += len(data)
                    # Rewind BytesIO to byte 0 so MinIO `put_object` reads the full payload.
                    buf.seek(0)
                    # Upload Hive-partitioned Parquet (`term_code=<tcode>/part-0.parquet`).
                    client.put_object(
                        # Target MinIO Bronze bucket and Hive-partitioned Parquet S3 key.
                        bucket,
                        f"sis/{prefix}/term_code={tcode}/part-0.parquet",
                        buf,
                        # Pass exact payload byte length for single-part streaming upload.
                        length=len(data),
                        content_type="application/octet-stream",
                    )
    finally:
        # Close PostgreSQL connection even if MinIO upload fails mid-loop.
        conn.close()

    # Convert accumulated byte counts to megabytes (`1048576 = 1024^2`) for summary.
    return {
        # Report total OLTP DB size, benchmarked table size, Zstd Parquet size, and rows.
        "pg_db_mb": round(pg_db_mb, 2),
        "pg_regs_plus_term_mb": round(pg_regs_mb + pg_term_mb, 2),
        "parquet_mb": round(total_parquet_bytes / 1048576.0, 3),
        "exported_rows": total_rows,
    }


def benchmark_workload_a(n_ops: int = 200) -> dict[str, float]:
    """Benchmark concurrent OLTP point updates routed through PgBouncer (port 6432).

    Samples ``n_ops`` composite primary keys from ``sis_student_registrations``
    and executes 8-thread concurrent idempotent ``UPDATE`` transactions via
    PgBouncer to measure p50/p95/p99 OLTP latency in milliseconds.

    Args:
        n_ops: Number of registration rows to sample and update.

    Returns:
        Dictionary with ``ops``, ``p50_ms``, ``p95_ms``, and ``p99_ms``.
    """
    # Connect through PgBouncer transaction pooler (port 6432) rather than direct Postgres.
    conn = pg_conn(port=6432)
    with conn.cursor() as cur:
        # Sample composite primary keys for point-update latency test.
        cur.execute("SELECT person_id, career_id, term_code, crn FROM sis_student_registrations LIMIT %s;", (n_ops,))
        keys = cur.fetchall()
    conn.close()

    def do_update(key: tuple[int, int, str, str]) -> float:
        """Execute a single composite-PK no-op update and return latency in ms.

        Args:
            key: Composite primary key ``(person_id, career_id, term_code, crn)``.

        Returns:
            Wall-clock transaction latency in milliseconds.
        """
        t0 = time.perf_counter()
        c = pg_conn(port=6432)
        try:
            # Using `with c` commits the transaction automatically on block exit
            # (or rolls back on exception) before `c.close()` returns the socket.
            with c, c.cursor() as cur:
                # No-op assignment exercises row lock, index lookup, and WAL commit
                # without mutating synthetic data.
                cur.execute(
                    """
                    UPDATE sis_student_registrations
                    SET last_attendance_date = last_attendance_date
                    WHERE person_id = %s AND career_id = %s AND term_code = %s AND crn = %s;
                    """,
                    key,
                )
        finally:
            # Always return pooled connection socket to PgBouncer on exit.
            c.close()
        # Return elapsed transaction time in milliseconds.
        return (time.perf_counter() - t0) * 1000.0

    # Simulate 8 concurrent registrar/student-portal sessions hitting PgBouncer.
    with ThreadPoolExecutor(max_workers=8) as pool:
        latencies = sorted(pool.map(do_update, keys))

    # Compute median, p95, and p99 latencies across completed transactions.
    p50 = statistics.median(latencies)
    p95 = latencies[int(0.95 * len(latencies)) - 1]
    p99 = latencies[int(0.99 * len(latencies)) - 1]
    return {"ops": len(latencies), "p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "p99_ms": round(p99, 2)}


def benchmark_workload_b() -> dict[str, object]:
    """Compare full-scan OLAP aggregation latency: Server 1 PostgreSQL vs. DuckDB over S3 Parquet.

    Runs the identical term-by-college DFW aggregation against PostgreSQL using
    ``EXPLAIN (ANALYZE, BUFFERS)`` and against DuckDB ``httpfs`` reading
    Hive-partitioned Parquet directly from MinIO Bronze.

    Returns:
        Dictionary containing ``pg_ms``, ``duck_ms``, ``groups``, and the
        trailing PostgreSQL query-plan execution summary lines.
    """
    oltp_sql = """
        SELECT term_code, college_code,
               COUNT(*) AS registrations,
               ROUND(100.0 * AVG(CASE WHEN is_dfw THEN 1 ELSE 0 END), 2) AS dfw_pct
        FROM sis_student_registrations_vw
        GROUP BY 1, 2
        ORDER BY 1, 2;
    """
    # Measure full-table sequential/parallel scan time on PostgreSQL first.
    conn = pg_conn()
    try:
        with conn.cursor() as cur:
            # Capture high-resolution start time around `EXPLAIN (ANALYZE, BUFFERS)`.
            t0 = time.perf_counter()
            # EXPLAIN (ANALYZE, BUFFERS) forces full server execution and returns timing/IO stats.
            cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + oltp_sql)
            plan_lines = [r[0] for r in cur.fetchall()]
            pg_ms = (time.perf_counter() - t0) * 1000.0
    finally:
        conn.close()

    # Parse endpoint host:port and TLS flag for DuckDB's S3 settings.
    raw_ep = os.getenv("MINIO_ENDPOINT", "http://localhost:9000")
    use_ssl = "true" if raw_ep.startswith("https://") else "false"
    endpoint = raw_ep.replace("http://", "").replace("https://", "").rstrip("/")
    ak, sk = get_minio_credentials("bronze-writer")
    # Open an ephemeral in-memory DuckDB engine and load the `httpfs` extension
    # so DuckDB can issue S3 range GETs directly against MinIO Parquet files.
    duck = duckdb.connect()
    duck.execute("INSTALL httpfs; LOAD httpfs;")
    # Configure S3 endpoint and `bronze-writer` credentials inside the DuckDB session.
    duck.execute(f"SET s3_endpoint='{endpoint}';")
    duck.execute(f"SET s3_access_key_id='{ak}';")
    duck.execute(f"SET s3_secret_access_key='{sk}';")
    # INVARIANT: MinIO local/container endpoints require path-style S3 URLs
    # (`s3_url_style='path'`), not AWS virtual-hosted bucket subdomains.
    duck.execute(f"SET s3_use_ssl={use_ssl}; SET s3_url_style='path';")

    bucket = os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze")
    # `hive_partitioning=true` extracts `term_code` from the `term_code=*/` S3 path
    # and enables DuckDB partition pruning + Parquet row-group projection pushdown.
    olap_sql = f"""
        SELECT term_code, college_code,
               COUNT(*) AS registrations,
               ROUND(100.0 * AVG(CASE WHEN is_dfw THEN 1 ELSE 0 END), 2) AS dfw_pct
        FROM read_parquet('s3://{bucket}/sis/sis_student_registrations/term_code=*/part-0.parquet', hive_partitioning=true)
        GROUP BY 1, 2
        ORDER BY 1, 2;
    """
    # Warm the S3 HTTP pool & metadata cache once before timing the steady-state scan.
    duck.execute(olap_sql).fetchall()  # warm S3 connection
    t1 = time.perf_counter()
    # Time the steady-state vectorized DuckDB Parquet aggregation across S3 partitions.
    rows = duck.execute(olap_sql).fetchall()
    duck_ms = (time.perf_counter() - t1) * 1000.0
    duck.close()

    # Return both engine latencies, group cardinality check, and Postgres plan tail.
    return {
        # Round millisecond timings to 2 decimal places and include last 3 plan summary lines.
        "pg_ms": round(pg_ms, 2),
        "duck_ms": round(duck_ms, 2),
        "groups": len(rows),
        "explain_tail": plan_lines[-3:],
    }


if __name__ == "__main__":
    exp = export_parquet_to_minio()
    wa = benchmark_workload_a()
    wb = benchmark_workload_b()
    print("EXPORT:", exp)
    print("WORKLOAD_A:", wa)
    print("WORKLOAD_B:", wb)
