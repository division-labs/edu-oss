FROM codercom/code-server@sha256:b38b1610d4571f3d63ef45ee6382ec5737fc333224f3e2e5a10e53bcead028ea

USER root

RUN mkdir -p /opt/eduoss-code-server/extensions \
    && chown -R 1000:1000 /opt/eduoss-code-server /home/coder

USER 1000

RUN for ext in \
      chuckjonas.duckdb \
      samuelcolvin.jinjahtml \
      sqlfluff.vscode-sqlfluff \
      charliermarsh.ruff \
      ms-python.python; do \
      code-server --user-data-dir /tmp/cs-build --extensions-dir /opt/eduoss-code-server/extensions --install-extension "$ext"; \
    done \
    && rm -rf /tmp/cs-build

EXPOSE 8080
