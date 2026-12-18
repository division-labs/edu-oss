#!/bin/sh
set -eu

mkdir -p "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins" "${TABULARIS_DATA_DIR:-/data}/db"
cp -rn /opt/tabularis-plugins/* "${TABULARIS_DATA_DIR:-/data}/.local/share/tabularis/plugins/"

if [ -f /ro-data/university_lakehouse_bi.duckdb ]; then
    BI_DB="${TABULARIS_DATA_DIR:-/data}/db/university_lakehouse_bi.duckdb"
    BI_TMP="${BI_DB}.tmp"
    cp /ro-data/university_lakehouse_bi.duckdb "$BI_TMP"
    # tabularis-duckdb-plugin v0.4.0 hardcodes schemas=["main"]; mirror main_gold/main_semantic into main
    BI_DB="$BI_TMP" perl -e '
        use strict;
        use warnings;
        use IPC::Open2;
        my $db = $ENV{BI_DB};
        my $plugin = "/opt/tabularis-plugins/duckdb/tabularis-duckdb-plugin";
        exit 0 unless -x $plugin;
        my $pid = open2(my $out, my $in, $plugin);
        my $q = "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema IN (\x27main_gold\x27, \x27main_semantic\x27) ORDER BY 1, 2";
        print $in qq({"jsonrpc":"2.0","id":1,"method":"execute_query","params":{"params":{"database":"$db"},"query":"$q"}}\n);
        my $resp = <$out>;
        my @stmts;
        while ($resp =~ /\["(main_[^"]+)","([^"]+)"\]/g) {
            my ($s, $t) = ($1, $2);
            if ($s eq "main_semantic") {
                push @stmts, "CREATE OR REPLACE VIEW main.\\\"$t\\\" AS SELECT * FROM \\\"$s\\\".\\\"$t\\\";";
            } else {
                push @stmts, "CREATE OR REPLACE TABLE main.\\\"$t\\\" AS SELECT * FROM \\\"$s\\\".\\\"$t\\\";";
            }
        }
        if (@stmts) {
            push @stmts, "CHECKPOINT;";
            my $batch = join(" ", @stmts);
            print $in qq({"jsonrpc":"2.0","id":2,"method":"execute_query","params":{"params":{"database":"$db"},"query":"$batch"}}\n);
            my $ack = <$out>;
            die "tabularis-entrypoint: DuckDB mirror failed: $ack\n" if $ack =~ /"error"/;
            print STDERR "tabularis-entrypoint: mirrored " . (scalar(@stmts) - 1) . " DuckDB objects into main schema\n";
        }
        close $in;
        close $out;
        waitpid($pid, 0);
    '
    mv -f "$BI_TMP" "$BI_DB"
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
