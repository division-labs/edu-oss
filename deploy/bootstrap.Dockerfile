FROM python:3.12-slim

LABEL org.opencontainers.image.title="eduoss-bootstrap" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    DUCKDB_PATH=/app/data/university_lakehouse.duckdb \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --extra phase1 --no-emit-project -o /tmp/requirements.txt \
    && uv pip install --no-cache -r /tmp/requirements.txt \
    && uv pip install --no-cache requests==2.34.2 PyYAML==6.0.5 python-dotenv==1.2.4 markdown-it-py==4.4.0 pydantic==2.14.4 \
    && rm -f /tmp/requirements.txt

COPY scripts/ /app/scripts/
COPY deploy/minio-iam/ /app/deploy/minio-iam/
COPY 01-oltp-olap-and-dba/ /app/01-oltp-olap-and-dba/
COPY 02-elt-and-orchestration/university_analytics/models/ /app/02-elt-and-orchestration/university_analytics/models/
COPY 02-elt-and-orchestration/university_analytics/seeds/ /app/02-elt-and-orchestration/university_analytics/seeds/
COPY 03-data-governance/ /app/03-data-governance/
COPY 04-bi-and-analytics/superset/ /app/04-bi-and-analytics/superset/
COPY 04-bi-and-analytics/Campus-Data-Literacy-Guide.md /app/04-bi-and-analytics/Campus-Data-Literacy-Guide.md
COPY 05-service-delivery-and-pm/ /app/05-service-delivery-and-pm/
COPY workspace/sql/ /app/workspace/sql/
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/

RUN groupadd --gid 10001 eduoss \
    && useradd --uid 10001 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /app/data/bi /app/data/analyst /app/logs /app/campus-overrides \
       /app/02-elt-and-orchestration/university_analytics/target \
    && chmod -R a+rX /usr/share/licenses/edu-oss \
    && chown -R eduoss:eduoss /app

USER eduoss

ENTRYPOINT ["python", "/app/scripts/console_provisioners.py"]
CMD ["--help"]
