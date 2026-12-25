#!/bin/sh
set -eu

mkdir -p "${TABULARIS_DATA_DIR:-/data}/db"

for src in /ro-data/*.duckdb /ro-analyst/*.duckdb; do
    [ -f "$src" ] || continue
    BI_DB="${TABULARIS_DATA_DIR:-/data}/db/$(basename "$src")"
    BI_TMP="${BI_DB}.tmp"
    cp "$src" "$BI_TMP"
    # tabularis-duckdb-plugin v0.4.0 hardcodes schemas=["main"]; mirror all non-system schemas as views in main
    BI_DB="$BI_TMP" perl -e '
        use strict;
        use warnings;
        use IPC::Open2;
        my $db = $ENV{BI_DB};
        my $plugin = "/opt/tabularis-plugins/duckdb/tabularis-duckdb-plugin";
        exit 0 unless -x $plugin;
        my $pid = open2(my $out, my $in, $plugin);
        my $q = "SELECT table_schema = \x27main\x27, hex(table_schema::BLOB), hex(table_name::BLOB) FROM information_schema.tables WHERE table_catalog = current_database() AND table_schema NOT IN (\x27pg_catalog\x27, \x27information_schema\x27) ORDER BY 1 DESC, 2, 3";
        print $in qq({"jsonrpc":"2.0","id":1,"method":"execute_query","params":{"params":{"database":"$db"},"query":"$q"}}\n);
        my $resp = <$out>;
        my (%main_taken, @entries, %name_count);
        while ($resp =~ /\[(true|false),"([0-9A-Fa-f]+)","([0-9A-Fa-f]+)"\]/g) {
            my ($is_main, $s, $t) = ($1, pack("H*", $2), pack("H*", $3));
            if ($is_main eq "true") {
                $main_taken{$t} = 1;
            } else {
                push @entries, [$s, $t];
                $name_count{$t}++;
            }
        }
        if (@entries) {
            my @stmts;
            for my $pair (@entries) {
                my ($s, $t) = @$pair;
                my $alias = ($name_count{$t} == 1 && !$main_taken{$t}) ? $t : "${s}__${t}";
                $main_taken{$alias} = 1;
                for ($alias, $s, $t) { s/"/""/g; s/\\/\\\\/g; }
                push @stmts, "CREATE OR REPLACE VIEW main.\\\"$alias\\\" AS SELECT * FROM \\\"$s\\\".\\\"$t\\\";";
            }
            push @stmts, "CHECKPOINT;";
            my $batch = join(" ", @stmts);
            print $in qq({"jsonrpc":"2.0","id":2,"method":"execute_query","params":{"params":{"database":"$db"},"query":"$batch"}}\n);
            my $ack = <$out>;
            die "tabularis-sync-duckdb: mirror failed: $ack\n" if $ack =~ /"error"/;
            print STDERR "tabularis-sync-duckdb: mirrored " . scalar(@entries) . " DuckDB views into main schema ($db)\n";
        }
        close $in;
        close $out;
        waitpid($pid, 0);
    '
    mv -f "$BI_TMP" "$BI_DB"
done
