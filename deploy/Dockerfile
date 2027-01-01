FROM python:3.12-slim

LABEL org.opencontainers.image.title="eduoss-app" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    DAGSTER_HOME=/app/.dagster \
    DUCKDB_PATH=/app/data/university_lakehouse.duckdb \
    PYTHONPATH=/app:/app/02-elt-and-orchestration

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    fonts-inter \
    libgomp1 \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --extra phase1 --extra phase2 --extra phase5 --extra phase6 --extra ml --no-emit-project -o /tmp/requirements.txt \
    && uv pip install --no-cache -r /tmp/requirements.txt \
    && uv pip install --no-cache python-dotenv==1.2.4 markdown-it-py==4.4.0 \
    && rm -f /tmp/requirements.txt \
    && mkdir -p /usr/local/share/eduoss \
    && curl -fsSL https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js -o /usr/local/share/eduoss/mermaid.min.js \
    && echo "a43bc1afd446f9c4cc66ac5dd45d02e8d65e26fc5344ec0ef787f88d6ddb6f9e  /usr/local/share/eduoss/mermaid.min.js" | sha256sum -c - \
    && python -c "import dagster_webserver, pathlib; p = pathlib.Path(dagster_webserver.__file__).parent / 'webapp' / 'build' / 'index.html'; s = p.read_text(encoding='utf-8'); tag = '<script nonce=\"NONCE-PLACEHOLDER\">try{if(!window.localStorage.getItem(\"dagster-theme\"))window.localStorage.setItem(\"dagster-theme\",\'\"Light\"\');}catch(e){}</script>'; p.write_text(s.replace('</head>', tag + '</head>', 1) if p.is_file() and 'dagster-theme' not in s else s, encoding='utf-8')"

COPY . .
RUN uv pip install --no-cache --no-deps --no-build-isolation -e . || uv pip install --no-cache --no-deps -e .
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/

RUN groupadd --gid 10001 eduoss \
    && useradd --uid 10001 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /app/.dagster /app/data/exports/ml /app/cookbook_work/site /app/logs /var/lib/eduoss/dlt-staging/tmp \
    && chmod -R a+rX /usr/share/licenses/edu-oss \
    && cd /app/02-elt-and-orchestration/university_analytics \
    && dbt deps \
    && dbt parse --target lint \
    && mkdir -p /app/.eduoss-baked-dbt-target \
    && cp -a /app/02-elt-and-orchestration/university_analytics/target/. /app/.eduoss-baked-dbt-target/ \
    && find /app/02-elt-and-orchestration/university_analytics/models /app/02-elt-and-orchestration/university_analytics/macros /app/contracts -type f 2>/dev/null | sort | xargs sha256sum | sha256sum | awk '{print $1}' > /app/.eduoss-image-stamp \
    && chmod +x /app/deploy/entrypoint.sh \
    && chown -R eduoss:eduoss /app /var/lib/eduoss

USER eduoss

EXPOSE 3000 8502

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["dagster-webserver"]
