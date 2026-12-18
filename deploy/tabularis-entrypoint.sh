#!/bin/sh
set -eu

mkdir -p "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins"
cp -rn /opt/tabularis-plugins/* "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins/"

/usr/local/bin/eduoss-sync-duckdb.sh

exec /usr/local/bin/docker-entrypoint.sh "$@"
