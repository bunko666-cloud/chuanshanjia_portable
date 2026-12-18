#!/usr/bin/env bash
# Functional check for chuanshanjia_portable on one PostgreSQL major version (used by GitHub Actions and locally).
# Installs the extension three ways (plain install_plain.sql, filesystem CREATE EXTENSION, pg_tle) and runs:
#   1) Python differential oracle (tests/oracle_chuanshanjia.py) across all 19 functions
#   2) Clean uninstall verification (DROP SCHEMA / DROP EXTENSION / pgtle.uninstall_extension)
# Functional check only (no timing/benchmarks).
set -euo pipefail
: "${PG:?set PG to the PostgreSQL major version}"
PG=$PG
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT=${1:-ci-results}
mkdir -p "$OUT"
BIN=/usr/lib/postgresql/$PG/bin
EXTDIR=$("$BIN/pg_config" --sharedir)/extension
PORT=${PGPORT:-55432}
WORK=${WORKDIR:-$(mktemp -d)}
mkdir -p "$WORK"
DATA="$WORK/pgdata_$PG"
RUNUSER=$(id -un)
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"

cleanup() {
  "$BIN/pg_ctl" -D "$DATA" stop -m fast >/dev/null 2>&1 || true
  if [ -f "$WORK/chuanshanjia_portable.control.saved" ]; then
    $SUDO mv "$WORK/chuanshanjia_portable.control.saved" "$EXTDIR/chuanshanjia_portable.control" 2>/dev/null || true
  fi
}
trap cleanup EXIT

"$BIN/initdb" -D "$DATA" -E UTF8 --locale=C.UTF-8 --auth=trust > "$OUT/initdb.log" 2>&1
"$BIN/pg_ctl" -D "$DATA" -l "$OUT/postgres.log" -w \
  -o "-p $PORT -k $WORK -c listen_addresses='' -c shared_preload_libraries=pg_tle" start >/dev/null
PSQL="$BIN/psql -X -q -h $WORK -p $PORT"
$PSQL -d postgres -Atc "SELECT version()"
$PSQL -d postgres -Atc "SELECT 1 FROM pg_roles WHERE rolname = '$RUNUSER'" | grep -q 1 || \
  $PSQL -d postgres -c "CREATE ROLE \"$RUNUSER\" SUPERUSER LOGIN"

$SUDO cp "$ROOT/chuanshanjia_portable.control" "$ROOT"/chuanshanjia_portable--*.sql "$EXTDIR/"

fail=0
printf "pg\tmode\tinstall\toracle_cases\toracle_pass\tuninstall\tresult\n" > "$OUT/ci_summary.tsv"
for m in plain fs tle; do
  db="ci_$m"
  $PSQL -d postgres -c "DROP DATABASE IF EXISTS $db" -c "CREATE DATABASE $db" > /dev/null
  L="$OUT/install_$m.log"
  irc=0
  case $m in
    plain)
      $PSQL -d $db -v ON_ERROR_STOP=1 -f "$ROOT/install_plain.sql" > "$L" 2>&1 || irc=$?
      ;;
    fs)
      $PSQL -d $db -v ON_ERROR_STOP=1 -c "CREATE SCHEMA chuanshanjia_portable" \
        -c "CREATE EXTENSION chuanshanjia_portable SCHEMA chuanshanjia_portable" > "$L" 2>&1 || irc=$?
      ;;
    tle)
      $SUDO mv "$EXTDIR/chuanshanjia_portable.control" "$WORK/chuanshanjia_portable.control.saved"
      { $PSQL -d $db -v ON_ERROR_STOP=1 -c "CREATE EXTENSION pg_tle" \
          -f "$ROOT/pgtle_install_chuanshanjia_portable.sql" -c "CREATE SCHEMA chuanshanjia_portable" \
          -c "CREATE EXTENSION chuanshanjia_portable SCHEMA chuanshanjia_portable"; } > "$L" 2>&1 || irc=$?
      $SUDO mv "$WORK/chuanshanjia_portable.control.saved" "$EXTDIR/chuanshanjia_portable.control"
      ;;
  esac

  tag="chuanshanjia_${m}"
  python3 "$ROOT/tests/oracle_chuanshanjia.py" --psql "$BIN/psql" --host "$WORK" --port "$PORT" --db "$db" \
    --rust-schema none --port-schema chuanshanjia_portable --outdir "$OUT" --tag "$tag" > "$OUT/oracle_$tag.log" 2>&1 || true
  read -r c p <<< "$(awk -F'\t' '$1=="TOTAL"{print $2,$4}' "$OUT/oracle_${tag}_summary.tsv")"
  f=$(awk -F'\t' 'NR>1 && $1=="py_vs_portable"' "$OUT/oracle_${tag}_failures.tsv" | wc -l)

  urc=0
  case $m in
    plain)
      $PSQL -d $db -v ON_ERROR_STOP=1 -f "$ROOT/uninstall_plain.sql" > "$OUT/uninstall_$m.log" 2>&1 || urc=$?
      ;;
    fs)
      $PSQL -d $db -v ON_ERROR_STOP=1 -f "$ROOT/uninstall_extension.sql" > "$OUT/uninstall_$m.log" 2>&1 || urc=$?
      ;;
    tle)
      { $PSQL -d $db -v ON_ERROR_STOP=1 -f "$ROOT/uninstall_extension.sql" \
          -c "SELECT pgtle.uninstall_extension('chuanshanjia_portable')"; } > "$OUT/uninstall_$m.log" 2>&1 || urc=$?
      ;;
  esac

  inst=ok; [ "$irc" -eq 0 ] || inst="FAIL(rc=$irc)"
  uninst=ok; [ "$urc" -eq 0 ] || uninst="FAIL(rc=$urc)"
  res=PASS
  if [ "$irc" -ne 0 ] || [ "$urc" -ne 0 ] || [ -z "$c" ] || [ "$c" -lt 80 ] || [ "$p" != "$c" ] || [ "$f" -ne 0 ]; then
    res=FAIL; fail=1
  fi
  printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$PG" "$m" "$inst" "$c" "$p" "$uninst" "$res" >> "$OUT/ci_summary.tsv"
  echo "PG $PG mode $m: install=$inst oracle=$p/$c failures=$f uninstall=$uninst -> $res"
done
cat "$OUT/ci_summary.tsv"
exit $fail
