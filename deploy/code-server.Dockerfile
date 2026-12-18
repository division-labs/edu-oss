FROM node:24-slim AS duckdb-node-deps

WORKDIR /opt/vscode-sqltools
RUN npm install --no-audit --no-fund @duckdb/node-api@1.5.6-r.2

FROM codercom/code-server@sha256:b38b1610d4571f3d63ef45ee6382ec5737fc333224f3e2e5a10e53bcead028ea

USER root

RUN ln -sf /usr/lib/code-server/lib/node /usr/local/bin/node \
    && mkdir -p /opt/eduoss-code-server/extensions /home/coder/.local/share/vscode-sqltools \
    && printf '%s' '/usr/lib/code-server/lib/node' > /home/coder/.local/share/vscode-sqltools/.node-runtime \
    && chown -R 1000:1000 /opt/eduoss-code-server /home/coder

COPY --from=duckdb-node-deps --chown=1000:1000 /opt/vscode-sqltools /home/coder/.local/share/vscode-sqltools

USER 1000

RUN for ext in \
      mtxr.sqltools \
      mtxr.sqltools-driver-pg \
      MaksimPeterburgskiy.duckdb-for-sqltools \
      samuelcolvin.jinjahtml \
      sqlfluff.vscode-sqlfluff \
      charliermarsh.ruff \
      ms-python.python; do \
      code-server --user-data-dir /tmp/cs-build --extensions-dir /opt/eduoss-code-server/extensions --install-extension "$ext"; \
    done \
    && rm -rf /tmp/cs-build

EXPOSE 8080
