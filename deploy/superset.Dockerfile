FROM apache/superset:4.1.1

USER root

RUN pip install --no-cache-dir \
    duckdb==1.5.6 \
    duckdb-engine==0.17.0

USER superset
