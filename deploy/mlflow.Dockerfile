FROM python:3.12-slim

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
    "mlflow>=2.18,<3.0" \
    "sqlalchemy>=2.0,<2.1" \
    "psycopg2-binary>=2.9" \
    "boto3>=1.35" \
    "gunicorn>=23.0"

RUN groupadd --gid 10002 eduoss \
    && useradd --uid 10002 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /mlflow \
    && chown -R eduoss:eduoss /mlflow

USER eduoss

EXPOSE 5000

CMD ["mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--workers", "2"]
