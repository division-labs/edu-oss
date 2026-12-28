FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /src

RUN pip install --no-cache-dir "zensical==0.1.7" "pyyaml==6.0.5" "python-dotenv==1.2.4" "pydantic==2.14.4"

COPY 01-oltp-olap-and-dba/ 01-oltp-olap-and-dba/
COPY 02-elt-and-orchestration/ 02-elt-and-orchestration/
COPY 03-data-governance/ 03-data-governance/
COPY 04-bi-and-analytics/ 04-bi-and-analytics/
COPY 05-service-delivery-and-pm/ 05-service-delivery-and-pm/
COPY 06-federal-reporting-accreditation-plan/ 06-federal-reporting-accreditation-plan/
COPY 07-executive-strategy-and-tco/ 07-executive-strategy-and-tco/
COPY docs/cookbook/ docs/cookbook/
COPY scripts/brand_tokens.py scripts/brand_tokens.py
COPY scripts/governance_manifest.py scripts/governance_manifest.py
COPY scripts/runtime_env.py scripts/runtime_env.py

ARG COOKBOOK_PUBLIC_URL=https://localhost/cookbook
ARG SUPERSET_PUBLIC_URL=https://localhost/superset
ARG FRAPPE_PUBLIC_URL=https://localhost/helpdesk
ARG OPENMETADATA_PUBLIC_URL=https://localhost/governance
ARG DAGSTER_PUBLIC_URL=https://localhost/dagster
ARG EDUAI_PUBLIC_URL=https://localhost/eduai
ARG MINIO_CONSOLE_URL=https://localhost/minio

ENV COOKBOOK_PUBLIC_URL=$COOKBOOK_PUBLIC_URL \
    SUPERSET_PUBLIC_URL=$SUPERSET_PUBLIC_URL \
    FRAPPE_PUBLIC_URL=$FRAPPE_PUBLIC_URL \
    OPENMETADATA_PUBLIC_URL=$OPENMETADATA_PUBLIC_URL \
    DAGSTER_PUBLIC_URL=$DAGSTER_PUBLIC_URL \
    EDUAI_PUBLIC_URL=$EDUAI_PUBLIC_URL \
    MINIO_CONSOLE_URL=$MINIO_CONSOLE_URL

RUN python 05-service-delivery-and-pm/ticketing/build_cookbook.py

FROM nginxinc/nginx-unprivileged:1.27-alpine

LABEL org.opencontainers.image.title="eduoss-cookbook" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

COPY --from=0 /src/data/cookbook/site /usr/share/nginx/html
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/
USER root
RUN rm -f /docker-entrypoint.d/10-listen-on-ipv6-by-default.sh \
    && chown -R 10001:101 /usr/share/nginx/html && chmod -R a+rX,ug+w /usr/share/nginx/html && chmod -R a+rX /usr/share/licenses/edu-oss

USER 101:101

EXPOSE 8080
