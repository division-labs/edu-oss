FROM python:3.12-slim

LABEL org.opencontainers.image.title="eduoss-mlflow" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

WORKDIR /mlflow

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

RUN uv pip install --no-cache \
    "mlflow>=3.18.0" \
    "pyarrow>=23.0.1" \
    "psycopg2-binary>=2.9" \
    "boto3>=1.35" \
    "gunicorn>=23.0"

COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/

RUN groupadd --gid 10002 eduoss \
    && useradd --uid 10002 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /mlflow \
    && chmod -R a+rX /usr/share/licenses/edu-oss \
    && chown -R eduoss:eduoss /mlflow

USER eduoss

EXPOSE 5000

CMD ["mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--workers", "2"]
