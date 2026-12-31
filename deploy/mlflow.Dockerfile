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
    "mlflow==3.19.0" \
    "pyarrow==26.0.1" \
    "psycopg2-binary==2.9.13" \
    "boto3==1.43.117" \
    "gunicorn==27.0.1" \
    && python -c "import mlflow, pathlib; p = pathlib.Path(mlflow.__file__).parent / 'server' / 'js' / 'build' / 'index.html'; s = p.read_text(encoding='utf-8'); tag = '<script>try{if(window.localStorage.getItem(\"_mlflow_dark_mode_toggle_enabled\")===null)window.localStorage.setItem(\"_mlflow_dark_mode_toggle_enabled\",\"false\");if(!window.localStorage.getItem(\"databricks-dark-mode-pref\"))window.localStorage.setItem(\"databricks-dark-mode-pref\",\"light\");}catch(e){}document.addEventListener(\"click\",function(ev){var a=ev.target&&ev.target.closest?ev.target.closest(\"a[href]\"):null;if(!a)return;var h=a.getAttribute(\"href\")||\"\";if(h.indexOf(\"/#/\")===0&&window.location.pathname&&window.location.pathname!==\"/\"){ev.preventDefault();window.location.hash=h.slice(1);}},true);(function(){var orig=window.open;if(typeof orig===\"function\"){window.open=function(u,t,f){if(typeof u===\"string\"&&u.indexOf(\"/#/\")===0&&window.location.pathname&&window.location.pathname!==\"/\"){u=window.location.pathname.replace(/\\/?$/,\"/\")+u.slice(1);}return orig.call(window,u,t,f);};}})();</script>'; p.write_text(s.replace('<head>', '<head>' + tag, 1) if p.is_file() and '_mlflow_dark_mode_toggle_enabled' not in s else s, encoding='utf-8')"

COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/

RUN groupadd --gid 10002 eduoss \
    && useradd --uid 10002 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /mlflow \
    && chmod -R a+rX /usr/share/licenses/edu-oss \
    && chown -R eduoss:eduoss /mlflow

USER eduoss

EXPOSE 5000

CMD ["mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--workers", "1"]
