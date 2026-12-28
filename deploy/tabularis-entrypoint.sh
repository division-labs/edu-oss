#!/bin/sh
set -eu

mkdir -p "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins"
cp -rn /opt/tabularis-plugins/* "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins/"

/usr/local/bin/eduoss-sync-duckdb.sh

# Lightweight background watcher so Tabularis picks up refreshed BI/Analyst snapshots automatically.
if [ "${TABULARIS_WATCH_SYNC:-true}" = "true" ] && [ "${1:-}" = "web" ]; then
    (
        last_sig=""
        while true; do
            cur_sig="$(stat -c '%Y' /ro-data/.snapshot_refreshed_at /ro-data/*.duckdb /ro-analyst/*.duckdb 2>/dev/null | tr '\n' ':' || true)"
            if [ -n "$cur_sig" ] && [ "$cur_sig" != "$last_sig" ]; then
                if [ -n "$last_sig" ]; then
                    /usr/local/bin/eduoss-sync-duckdb.sh >/dev/null 2>&1 || true
                fi
                last_sig="$cur_sig"
            fi
            sleep "${TABULARIS_WATCH_INTERVAL:-30}"
        done
    ) &
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
