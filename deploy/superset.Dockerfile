FROM apache/superset:4.1.1

USER root

RUN pip install --no-cache-dir --root-user-action=ignore \
    duckdb==1.5.6 \
    duckdb-engine==0.17.0 \
    psycopg2-binary>=2.9 \
    pillow>=10.0

USER superset
