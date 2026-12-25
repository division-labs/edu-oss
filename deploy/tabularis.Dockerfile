FROM ghcr.io/tabularisdb/tabularis@sha256:1250ce43999474edd993debd015a08f90a741b741cb34902a1209456a3e2b3f8

LABEL org.opencontainers.image.title="eduoss-tabularis" \
      org.opencontainers.image.source="https://github.com/division-labs/edu-oss" \
      org.opencontainers.image.vendor="Division Labs" \
      org.opencontainers.image.licenses="Apache-2.0"

USER root

RUN apt-get update && apt-get install -y --no-install-recommends unzip \
    && rm -rf /var/lib/apt/lists/* \
    && arch="$(uname -m)" \
    && case "$arch" in \
        x86_64|amd64) P_ARCH="linux-x64" ;; \
        aarch64|arm64) P_ARCH="linux-arm64" ;; \
        *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
    esac \
    && mkdir -p /opt/tabularis-plugins/postgresql /opt/tabularis-plugins/duckdb /ro-data /ro-analyst /exports/ml /workspace/sql \
    && curl -fsSL "https://github.com/TabularisDB/tabularis-postgresql-plugin/releases/download/v1.0.0-rc.17/postgresql-plugin-${P_ARCH}.zip" -o /tmp/pg.zip \
    && unzip -q /tmp/pg.zip -d /opt/tabularis-plugins/postgresql \
    && chmod +x /opt/tabularis-plugins/postgresql/postgresql-plugin \
    && curl -fsSL "https://github.com/TabularisDB/tabularis-duckdb-plugin/releases/download/v0.4.0/duckdb-plugin-${P_ARCH}.zip" -o /tmp/duck.zip \
    && unzip -q /tmp/duck.zip -d /opt/tabularis-plugins/duckdb \
    && chmod +x /opt/tabularis-plugins/duckdb/tabularis-duckdb-plugin \
    && rm -f /tmp/pg.zip /tmp/duck.zip \
    && chown -R 10001:10001 /opt/tabularis-plugins /exports/ml /workspace/sql

COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/licenses/edu-oss/
COPY deploy/tabularis-entrypoint.sh /usr/local/bin/eduoss-tabularis-entrypoint.sh
COPY deploy/tabularis-sync-duckdb.sh /usr/local/bin/eduoss-sync-duckdb.sh
RUN chmod -R a+rX /usr/share/licenses/edu-oss \
    && chmod 755 /usr/local/bin/eduoss-tabularis-entrypoint.sh /usr/local/bin/eduoss-sync-duckdb.sh

USER 10001:10001

ENTRYPOINT ["tini", "--", "/usr/local/bin/eduoss-tabularis-entrypoint.sh"]
CMD ["web"]
