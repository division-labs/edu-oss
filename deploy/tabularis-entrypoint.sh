#!/bin/sh
set -eu

mkdir -p "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins" "${TABULARIS_DATA_DIR:-/data}/db"
cp -rn /opt/tabularis-plugins/* "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins/"

if [ -f /ro-data/university_lakehouse_bi.duckdb ]; then
    cp /ro-data/university_lakehouse_bi.duckdb "${TABULARIS_DATA_DIR:-/data}/db/university_lakehouse_bi.duckdb"
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
