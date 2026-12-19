FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    DAGSTER_HOME=/app/.dagster \
    DUCKDB_PATH=/app/data/university_lakehouse.duckdb \
    PYTHONPATH=/app/02-elt-and-orchestration

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

COPY pyproject.toml ./
RUN uv pip install --no-cache -e ".[phase1,phase2,phase6]" python-dotenv markdown-it-py

COPY . .

RUN groupadd --gid 10001 eduoss \
    && useradd --uid 10001 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /app/.dagster /app/data/exports /app/logs \
    && cd /app/02-elt-and-orchestration/university_analytics \
    && dbt deps \
    && dbt parse --target lint \
    && chmod +x /app/deploy/entrypoint.sh \
    && chown -R eduoss:eduoss /app

USER eduoss

EXPOSE 3000 8502

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["dagster-webserver"]
