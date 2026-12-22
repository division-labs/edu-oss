FROM apache/superset:4.1.1

LABEL org.opencontainers.image.title="eduoss-superset" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

USER root

COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/

RUN chmod -R a+rX /usr/share/licenses/edu-oss \
    && pip install --no-cache-dir --root-user-action=ignore \
    duckdb==1.5.6 \
    duckdb-engine==0.17.0 \
    psycopg2-binary==2.9.13 \
    pillow==12.3.0

USER superset
