FROM python:3.12-slim

ARG VSCODIUM_VERSION=1.143.17232

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    libatomic1 \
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
    && mkdir -p /opt/vscodium /opt/eduoss-vscodium/extensions \
    && tar -xzf /tmp/vscodium.tar.gz -C /opt/vscodium \
    && rm -f /tmp/vscodium.tar.gz /tmp/vscodium.sha256 \
    && groupadd --gid 1000 eduoss \
    && useradd --uid 1000 --gid eduoss --create-home --shell /bin/bash eduoss \
    && mkdir -p /home/eduoss/workspace/scratch /home/eduoss/.vscodium-server/data/User \
    && chown -R 1000:1000 /opt/vscodium /opt/eduoss-vscodium /home/eduoss

USER 1000:1000

RUN for ext in \
      samuelcolvin.jinjahtml \
      sqlfluff.vscode-sqlfluff \
      charliermarsh.ruff \
      ms-python.python; do \
      /opt/vscodium/bin/codium-server \
        --accept-server-license-terms \
        --user-data-dir /tmp/vsc-build \
        --extensions-dir /opt/eduoss-vscodium/extensions \
        --install-extension "$ext"; \
    done \
    && rm -rf /tmp/vsc-build

EXPOSE 8080

ENTRYPOINT ["/opt/vscodium/bin/codium-server"]
CMD ["--host", "0.0.0.0", "--port", "8080", "--without-connection-token", "--accept-server-license-terms", "--telemetry-level", "off", "--server-base-path", "/ide", "--extensions-dir", "/opt/eduoss-vscodium/extensions", "--server-data-dir", "/home/eduoss/.vscodium-server", "--user-data-dir", "/home/eduoss/.vscodium-server/data"]
