#!/usr/bin/env bash
# =============================================================================
# Setu — Postgres backups for the Compose stack (Phase 11, SPEC §4 Reliability:
# "daily Postgres backups; restore tested and documented").
#
# Runs inside the `backup` service (the same pinned postgres image as the
# database, so pg_dump matches the server version), as a non-root user.
#
#   backup.sh loop                 the service: a backup now if the newest one is
#                                  older than BACKUP_INTERVAL_SECONDS, then every
#                                  interval; old backups pruned after each run
#   backup.sh once                 one backup now (`make backup`)
#   backup.sh restore-test [FILE]  restore FILE (default: newest) into a scratch
#                                  database, compare every table's row count with
#                                  the counts recorded at backup time, drop it
#                                  (`make restore-test`)
#   backup.sh restore FILE         replace the live database with FILE
#                                  (`make restore`, which stops the app first)
#
# Each backup is two files in BACKUP_DIR (./backups on the host):
#   setu-20261201T020000Z.dump     pg_dump custom format (compressed; pg_restore
#                                  can restore all or part of it)
#   setu-20261201T020000Z.counts   "table|rows" for every table, counted in the
#                                  SAME snapshot as the dump, so a restore can be
#                                  checked exactly even while the shop is taking
#                                  orders during the backup
#
# Alternatives not taken: a third-party backup image (another image to trust
# and pin); cron in the container (needs root for crond); pg_basebackup/WAL
# archiving (point-in-time recovery: CloudNativePG does that on k3s, Phase 14).
# =============================================================================
set -euo pipefail

# libpq reads PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE from the environment.
BACKUP_DIR=${BACKUP_DIR:-/backups}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-7}
INTERVAL=${BACKUP_INTERVAL_SECONDS:-86400}
SCRATCH_DB=${PGDATABASE}_restore_test

log() { printf '{"ts":"%s","logger":"backup","msg":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

# Row count of every table in the public schema, one "table|rows" line each, sorted.
# One statement (query_to_xml runs a count per table inside it), so it can run in
# the dump's snapshot transaction below.
COUNTS_SQL="SELECT table_name || '|' || (xpath('/row/c/text()',
  query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text
  FROM information_schema.tables
  WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
  ORDER BY table_name;"

backup_once() {
  mkdir -p "$BACKUP_DIR"
  local name; name="setu-$(date -u +%Y%m%dT%H%M%SZ)"
  local dump="$BACKUP_DIR/$name.dump" counts="$BACKUP_DIR/$name.counts"

  # Hold one REPEATABLE READ transaction open in a background psql, export its
  # snapshot, and have pg_dump use that snapshot: the dump and the row counts
  # then see exactly the same data.
  coproc PSQL { psql -X -q -A -t -v ON_ERROR_STOP=1; }
  echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();" >&"${PSQL[1]}"
  local snapshot; read -r snapshot <&"${PSQL[0]}"
  [ -n "$snapshot" ] || die "could not export a snapshot"

  # Written to .partial first and renamed at the end, so a crash never leaves a
  # file that looks like a finished backup.
  pg_dump --format=custom --snapshot="$snapshot" --file="$dump.partial" || die "pg_dump failed"
  echo "$COUNTS_SQL SELECT '__end__';" >&"${PSQL[1]}"
  : > "$counts.partial"
  local line
  while read -r line <&"${PSQL[0]}"; do
    [ "$line" = "__end__" ] && break
    echo "$line" >> "$counts.partial"
  done
  echo "COMMIT;" >&"${PSQL[1]}"
  local pid=$PSQL_PID
  eval "exec ${PSQL[1]}>&-"   # end of input: psql exits
  wait "$pid" || true

  # The dump must be readable: list its table of contents.
  pg_restore --list "$dump.partial" > /dev/null || die "pg_restore can't read $dump.partial"
  mv "$dump.partial" "$dump"
  mv "$counts.partial" "$counts"
  log "backup written: $name.dump ($(du -h "$dump" | cut -f1), $(wc -l < "$counts") tables)"
  prune
}

prune() {
  # Keep KEEP_DAYS days of backups; delete older pairs and any stale .partial.
  find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'setu-*.dump' -o -name 'setu-*.counts' -o -name '*.partial' \) \
    -mmin "+$((KEEP_DAYS * 24 * 60))" -print -delete | while read -r f; do log "pruned $(basename "$f")"; done
}

# `|| true`: with no backups yet, ls fails, and under `set -e -o pipefail` that would end the script.
newest() { ls -1 "$BACKUP_DIR"/setu-*.dump 2>/dev/null | sort | tail -n 1 || true; }

age_seconds() { echo $(( $(date +%s) - $(stat -c %Y "$1") )); }

restore_test() {
  local dump=${1:-$(newest)}
  [ -n "$dump" ] && [ -f "$dump" ] || die "no backup to test (looked in $BACKUP_DIR)"
  local counts="${dump%.dump}.counts"
  [ -f "$counts" ] || die "missing $(basename "$counts")"
  log "restore test: $(basename "$dump") into scratch database $SCRATCH_DB"

  dropdb --if-exists "$SCRATCH_DB"
  createdb "$SCRATCH_DB"
  # --no-owner: objects belong to whoever restores. --exit-on-error: any error fails the test.
  pg_restore --no-owner --exit-on-error --dbname="$SCRATCH_DB" "$dump"
  local restored; restored=$(psql -X -q -A -t -d "$SCRATCH_DB" -c "$COUNTS_SQL")
  dropdb "$SCRATCH_DB"

  if diff <(cat "$counts") <(echo "$restored") > /tmp/restore-diff; then
    local rows; rows=$(awk -F'|' '{s += $2} END {print s}' "$counts")
    log "restore test OK: $(wc -l < "$counts") tables, $rows rows, every count matches"
  else
    cat /tmp/restore-diff
    die "restore test FAILED: row counts differ (above: < recorded, > restored)"
  fi
}

restore_live() {
  local dump=${1:-}
  [ -n "$dump" ] && [ -f "$dump" ] || die "usage: backup.sh restore FILE"
  log "restoring $(basename "$dump") over database $PGDATABASE"
  # --clean --if-exists: drop each object before recreating it. --single-transaction:
  # all or nothing; a failure leaves the database as it was.
  pg_restore --clean --if-exists --no-owner --single-transaction --exit-on-error \
    --dbname="$PGDATABASE" "$dump"
  log "restore finished"
}

case "${1:-}" in
  once) backup_once ;;
  restore-test) restore_test "${2:-}" ;;
  restore) restore_live "${2:-}" ;;
  loop)
    # This script is PID 1 in its container, and PID 1 ignores SIGTERM unless it
    # handles it: without this trap, `docker compose stop` would wait 10 s and SIGKILL.
    trap 'log "stopping"; exit 0' TERM INT
    log "backup loop: every ${INTERVAL}s, keeping ${KEEP_DAYS} days, into $BACKUP_DIR"
    while true; do
      last=$(newest)
      if [ -z "$last" ] || [ "$(age_seconds "$last")" -ge "$INTERVAL" ]; then
        # A subshell, so a failed backup (die → exit) doesn't end the loop.
        if (backup_once); then
          wait_for=$INTERVAL
        else
          log "ERROR: backup failed; retrying in 1 hour"
          wait_for=3600
        fi
      else
        wait_for=$(( INTERVAL - $(age_seconds "$last") ))
        log "newest backup $(basename "$last") is recent; next in ${wait_for}s"
      fi
      # `sleep & wait`: SIGTERM from `docker compose stop` interrupts the wait at
      # once instead of after the sleep ends.
      sleep "$wait_for" & wait $! || true
    done
    ;;
  *) die "usage: backup.sh loop|once|restore-test [FILE]|restore FILE" ;;
esac
