FROM python:3.12-slim

LABEL org.opencontainers.image.title="eduoss-vscodium" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

ARG VSCODIUM_VERSION=1.143.17232

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/eduoss-venv \
    JUPYTER_PATH=/opt/eduoss-venv/share/jupyter \
    JUPYTER_RUNTIME_DIR=/tmp/jupyter-runtime \
    GIT_CONFIG_GLOBAL=/home/eduoss/.config/git/config \
    PYTHONPATH="/app:/app/02-elt-and-orchestration:/app/02-elt-and-orchestration/ingestion:/app/04-bi-and-analytics:/app/04-bi-and-analytics/ai_assistant:/app/04-bi-and-analytics/ml" \
    PATH="/opt/eduoss-venv/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    fonts-inter \
    git \
    libatomic1 \
    libgomp1 \
    libpq5 \
    openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && arch="$(uname -m)" \
    && case "$arch" in \
        x86_64|amd64) C_ARCH="x64" ;; \
        aarch64|arm64) C_ARCH="arm64" ;; \
        *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/VSCodium/vscodium/releases/download/${VSCODIUM_VERSION}/vscodium-reh-web-linux-${C_ARCH}-${VSCODIUM_VERSION}.tar.gz" -o /tmp/vscodium.tar.gz \
    && curl -fsSL "https://github.com/VSCodium/vscodium/releases/download/${VSCODIUM_VERSION}/vscodium-reh-web-linux-${C_ARCH}-${VSCODIUM_VERSION}.tar.gz.sha256" -o /tmp/vscodium.sha256 \
    && (cd /tmp && awk '{print $1 "  vscodium.tar.gz"}' vscodium.sha256 | sha256sum -c -) \
    && mkdir -p /opt/vscodium /opt/eduoss-vscodium/extensions /opt/eduoss-venv \
    && tar -xzf /tmp/vscodium.tar.gz -C /opt/vscodium \
    && rm -f /tmp/vscodium.tar.gz /tmp/vscodium.sha256 \
    && groupadd --gid 1000 eduoss \
    && useradd --uid 1000 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /home/eduoss/workspace/projects /home/eduoss/workspace/ml /home/eduoss/workspace/ai_prompts /home/eduoss/workspace/statutory_reporting /home/eduoss/workspace/exports /home/eduoss/workspace/scratch /home/eduoss/git-origin /home/eduoss/.vscodium-server/data/User /home/eduoss/.vscodium-server/data/Machine \
    && chown -R 1000:1000 /opt/vscodium /opt/eduoss-vscodium /opt/eduoss-venv /home/eduoss

COPY deploy/vscodium/patch_webview.py /tmp/patch_webview.py
RUN python3 /tmp/patch_webview.py && rm -f /tmp/patch_webview.py && chown -R 1000:1000 /opt/vscodium

COPY deploy/vscodium/settings.json /opt/eduoss-vscodium/default-settings.json
COPY deploy/vscodium/templates /opt/eduoss-vscodium/templates
COPY deploy/vscodium/WORKSPACE_AGENTS.md /home/eduoss/workspace/AGENTS.md
COPY deploy/vscodium/configure_runtime.py /opt/eduoss-vscodium/configure_runtime.py
COPY eduoss/__init__.py /opt/eduoss-vscodium/eduoss/__init__.py
COPY eduoss/contracts/__init__.py /opt/eduoss-vscodium/eduoss/contracts/__init__.py
COPY eduoss/contracts/api.py /opt/eduoss-vscodium/eduoss/contracts/api.py
COPY eduoss/contracts/governance.py /opt/eduoss-vscodium/eduoss/contracts/governance.py
COPY eduoss/contracts/schema_discovery.py /opt/eduoss-vscodium/eduoss/contracts/schema_discovery.py
COPY eduoss/core/__init__.py /opt/eduoss-vscodium/eduoss/core/__init__.py
COPY eduoss/core/clients.py /opt/eduoss-vscodium/eduoss/core/clients.py
COPY eduoss/core/env.py /opt/eduoss-vscodium/eduoss/core/env.py
COPY eduoss/core/schema_discovery.py /opt/eduoss-vscodium/eduoss/core/schema_discovery.py
COPY eduoss/core/urls.py /opt/eduoss-vscodium/eduoss/core/urls.py
COPY eduoss/ops/__init__.py /opt/eduoss-vscodium/eduoss/ops/__init__.py
COPY eduoss/ops/ide_schema_mcp.py /opt/eduoss-vscodium/eduoss/ops/ide_schema_mcp.py
RUN printf 'export PATH="/opt/eduoss-venv/bin:${PATH}"\nexport PYTHONPATH="/app:/app/02-elt-and-orchestration:/app/02-elt-and-orchestration/ingestion:/app/04-bi-and-analytics:/app/04-bi-and-analytics/ai_assistant:/app/04-bi-and-analytics/ml"\n' > /etc/profile.d/eduoss-venv.sh \
    && chmod 644 /etc/profile.d/eduoss-venv.sh \
    && chown 1000:1000 /home/eduoss/workspace/AGENTS.md \
    && printf 'export PATH="/opt/eduoss-venv/bin:${PATH}"\nexport PYTHONPATH="/app:/app/02-elt-and-orchestration:/app/02-elt-and-orchestration/ingestion:/app/04-bi-and-analytics:/app/04-bi-and-analytics/ai_assistant:/app/04-bi-and-analytics/ml"\n' >> /home/eduoss/.bashrc \
    && chown 1000:1000 /home/eduoss/.bashrc \
    && printf '#!/bin/sh\nset -e\nmkdir -p /home/eduoss/.vscodium-server/data/Machine /home/eduoss/.vscodium-server/data/User /home/eduoss/.config/git\nmachine_cfg="/home/eduoss/.vscodium-server/data/Machine/settings.json"\nuser_cfg="/home/eduoss/.vscodium-server/data/User/settings.json"\nif [ -d "$machine_cfg" ]; then rmdir "$machine_cfg" 2>/dev/null || rm -rf "$machine_cfg"; fi\ncp /opt/eduoss-vscodium/default-settings.json "$machine_cfg"\nPYTHONPATH=/opt/eduoss-vscodium python3 /opt/eduoss-vscodium/configure_runtime.py\nif [ -d "$user_cfg" ]; then rmdir "$user_cfg" 2>/dev/null || rm -rf "$user_cfg"; fi\nif [ ! -s "$user_cfg" ]; then printf "{}\\n" > "$user_cfg"; fi\ngit config --global --add safe.directory "*"\ngit config --global init.defaultBranch main\ngit_email="${EDUOSS_WORKSPACE_USER:-analyst@eduoss.local}"\ngit_name="${git_email%%%%@*}"\ngit config --global user.email "$git_email"\ngit config --global user.name "$git_name"\nbare_origin="/home/eduoss/git-origin/campus-workspace.git"\nif [ -w "/home/eduoss/git-origin" ] && [ ! -f "$bare_origin/HEAD" ]; then\n  git init --bare --initial-branch=main "$bare_origin" >/dev/null 2>&1 || true\nfi\nscratch_repo="/home/eduoss/workspace/scratch"\nif [ -w "$scratch_repo" ] && [ ! -d "$scratch_repo/.git" ]; then\n  git -C "$scratch_repo" init --initial-branch=main >/dev/null 2>&1 || true\n  remote_url="${EDUOSS_CAMPUS_GIT_REMOTE:-$bare_origin}"\n  if [ -n "$remote_url" ] && { [ -d "$remote_url" ] || printf "%%s" "$remote_url" | grep -qE "^(https?|ssh|git)://"; }; then\n    git -C "$scratch_repo" remote add origin "$remote_url" >/dev/null 2>&1 || true\n  fi\nfi\nexec /opt/vscodium/bin/codium-server "$@"\n' > /opt/eduoss-vscodium/entrypoint.sh \
    && chmod +x /opt/eduoss-vscodium/entrypoint.sh \
    && chown -R 1000:1000 /opt/eduoss-vscodium

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

COPY pyproject.toml uv.lock /tmp/eduoss-deps/
RUN uv venv /opt/eduoss-venv --python 3.12 --seed \
    && uv export --directory /tmp/eduoss-deps --frozen --no-dev --extra phase1 --extra phase2 --extra phase5 --extra phase6 --extra ml --no-emit-project -o /tmp/requirements.txt \
    && uv pip install --python /opt/eduoss-venv/bin/python --no-cache -r /tmp/requirements.txt \
    && uv pip install --python /opt/eduoss-venv/bin/python --no-cache "ruff==0.17.8" "sqlfluff==4.6.1" \
    && rm -rf /tmp/eduoss-deps /tmp/requirements.txt \
    && chown -R 1000:1000 /opt/eduoss-venv

COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/
RUN chmod -R a+rX /usr/share/licenses/edu-oss

USER 1000:1000

RUN /opt/eduoss-venv/bin/python -m ipykernel install --prefix /opt/eduoss-venv --name eduoss-ml --display-name "EduOSS Python 3.12 (ML + dbt)" \
    && for ext in \
      samuelcolvin.jinjahtml \
      sqlfluff.vscode-sqlfluff \
      charliermarsh.ruff \
      redhat.vscode-yaml \
      dvirtz.parquet-viewer \
      bierner.markdown-mermaid \
      ms-python.python \
      ms-toolsai.jupyter \
      rjmacarthy.twinny; do \
      /opt/vscodium/bin/codium-server \
        --accept-server-license-terms \
        --user-data-dir /tmp/vsc-build \
        --extensions-dir /opt/eduoss-vscodium/extensions \
        --install-extension "$ext"; \
    done \
    && find /opt/eduoss-vscodium/extensions -maxdepth 1 -type d -name 'ms-python.debugpy-*' -exec mkdir -p '{}/.noConfigDebugAdapterEndpoints' \; \
    && PYTHONPATH=/opt/eduoss-vscodium python3 /opt/eduoss-vscodium/configure_runtime.py --patch-extensions \
    && rm -rf /tmp/vsc-build

EXPOSE 8080

ENTRYPOINT ["/opt/eduoss-vscodium/entrypoint.sh"]
CMD ["--host", "0.0.0.0", "--port", "8080", "--without-connection-token", "--accept-server-license-terms", "--telemetry-level", "off", "--disable-workspace-trust", "--server-base-path", "/ide", "--extensions-dir", "/opt/eduoss-vscodium/extensions", "--server-data-dir", "/home/eduoss/.vscodium-server", "--user-data-dir", "/home/eduoss/.vscodium-server/data"]
