#!/usr/bin/env python3
"""Export term-partitioned Parquet to MinIO and benchmark OLTP vs. OLAP workloads."""

from __future__ import annotations

import io
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb
import psycopg2
import pyarrow as pa
import pyarrow.parquet as pq
from dotenv import load_dotenv
from minio import Minio

load_dotenv()


def pg_conn(port: int | None = None) -> psycopg2.extensions.connection:
    return psycopg2.connect(
        host=os.getenv("SIS_POSTGRES_HOST", "localhost"),
        port=port or int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        user=os.getenv("SIS_POSTGRES_USER", "sis_admin"),
        password=os.getenv("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
    )


def export_parquet_to_minio() -> dict[str, float]:
    endpoint = os.getenv("MINIO_ENDPOINT", "http://localhost:9000").replace("http://", "").replace("https://", "")
    client = Minio(
        endpoint,
        access_key=os.getenv("MINIO_ROOT_USER", "minioadmin"),
        secret_key=os.getenv("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=False,
    )
    bucket = os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    conn = pg_conn()
    total_parquet_bytes = 0
    total_rows = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    ROUND((SELECT SUM(pg_total_relation_size(inhrelid))
                           FROM pg_inherits WHERE inhparent = 'sis_student_registrations'::regclass) / 1048576.0, 2),
                    ROUND(pg_total_relation_size('sis_student_term_record') / 1048576.0, 2),
                    ROUND(pg_database_size('sis_oltp') / 1048576.0, 2);
                """
            )
            pg_regs_mb, pg_term_mb, pg_db_mb = [float(x or 0.0) for x in cur.fetchone()]

            for view_name, prefix in [
                ("sis_student_term_record_vw", "sis_student_term_record"),
                ("sis_student_registrations_vw", "sis_student_registrations"),
            ]:
                cur.execute(f"SELECT DISTINCT term_code FROM {view_name} ORDER BY 1;")
                terms = [r[0] for r in cur.fetchall()]
                for tcode in terms:
                    cur.execute(
                        f"SELECT * FROM {view_name} WHERE term_code = %s ORDER BY term_code, college_code;",
                        (tcode,),
                    )
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                    if not rows:
                        continue
                    total_rows += len(rows)
                    table = pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)})
                    buf = io.BytesIO()
                    pq.write_table(table, buf, compression="zstd")
                    data = buf.getvalue()
                    total_parquet_bytes += len(data)
                    buf.seek(0)
                    client.put_object(
                        bucket,
                        f"sis/{prefix}/term_code={tcode}/part-0.parquet",
                        buf,
                        length=len(data),
                        content_type="application/octet-stream",
                    )
    finally:
        conn.close()

    return {
        "pg_db_mb": round(pg_db_mb, 2),
        "pg_regs_plus_term_mb": round(pg_regs_mb + pg_term_mb, 2),
        "parquet_mb": round(total_parquet_bytes / 1048576.0, 3),
        "exported_rows": total_rows,
    }


def benchmark_workload_a(n_ops: int = 200) -> dict[str, float]:
    conn = pg_conn(port=6432)
    with conn.cursor() as cur:
        cur.execute("SELECT person_id, career_id, term_code, crn FROM sis_student_registrations LIMIT %s;", (n_ops,))
        keys = cur.fetchall()
    conn.close()

    def do_update(key: tuple[int, int, str, str]) -> float:
        t0 = time.perf_counter()
        c = pg_conn(port=6432)
        try:
            with c, c.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sis_student_registrations
                    SET last_attendance_date = last_attendance_date
                    WHERE person_id = %s AND career_id = %s AND term_code = %s AND crn = %s;
                    """,
                    key,
                )
        finally:
            c.close()
        return (time.perf_counter() - t0) * 1000.0

    with ThreadPoolExecutor(max_workers=8) as pool:
        latencies = sorted(pool.map(do_update, keys))

    p50 = statistics.median(latencies)
    p95 = latencies[int(0.95 * len(latencies)) - 1]
    p99 = latencies[int(0.99 * len(latencies)) - 1]
    return {"ops": len(latencies), "p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "p99_ms": round(p99, 2)}


def benchmark_workload_b() -> dict[str, object]:
    oltp_sql = """
        SELECT term_code, college_code,
               COUNT(*) AS registrations,
               ROUND(100.0 * AVG(CASE WHEN is_dfw THEN 1 ELSE 0 END), 2) AS dfw_pct
        FROM sis_student_registrations_vw
        GROUP BY 1, 2
        ORDER BY 1, 2;
    """
    conn = pg_conn()
    try:
        with conn.cursor() as cur:
            t0 = time.perf_counter()
            cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + oltp_sql)
            plan_lines = [r[0] for r in cur.fetchall()]
            pg_ms = (time.perf_counter() - t0) * 1000.0
    finally:
        conn.close()

    endpoint = os.getenv("MINIO_ENDPOINT", "http://localhost:9000").replace("http://", "").replace("https://", "")
    duck = duckdb.connect()
    duck.execute("INSTALL httpfs; LOAD httpfs;")
    duck.execute(f"SET s3_endpoint='{endpoint}';")
    duck.execute(f"SET s3_access_key_id='{os.getenv('MINIO_ROOT_USER', 'minioadmin')}';")
    duck.execute(f"SET s3_secret_access_key='{os.getenv('MINIO_ROOT_PASSWORD', 'change_me_local_minio')}';")
    duck.execute("SET s3_use_ssl=false; SET s3_url_style='path';")

    bucket = os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze")
    olap_sql = f"""
        SELECT term_code, college_code,
               COUNT(*) AS registrations,
               ROUND(100.0 * AVG(CASE WHEN is_dfw THEN 1 ELSE 0 END), 2) AS dfw_pct
        FROM read_parquet('s3://{bucket}/sis/sis_student_registrations/term_code=*/part-0.parquet', hive_partitioning=true)
        GROUP BY 1, 2
        ORDER BY 1, 2;
    """
    duck.execute(olap_sql).fetchall()  # warm S3 connection
    t1 = time.perf_counter()
    rows = duck.execute(olap_sql).fetchall()
    duck_ms = (time.perf_counter() - t1) * 1000.0
    duck.close()

    return {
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
