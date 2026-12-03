#!/usr/bin/env bash
# Start a throwaway local Postgres 16 on /tmp:54329 (for development and tests only).
set -euo pipefail
PGBIN=${PGBIN:-/usr/lib/postgresql/16/bin}
DATA=${PGDATA_DIR:-/var/tmp/brand-ai-pg}
if [ ! -d "$DATA" ]; then
  mkdir -p "$DATA" && chown postgres "$DATA"
  su postgres -c "$PGBIN/initdb -D $DATA -A trust -U postgres" >/dev/null
fi
chown -R postgres "$DATA"
if ! $PGBIN/pg_isready -h /tmp -p 54329 >/dev/null 2>&1; then
  su postgres -c "$PGBIN/pg_ctl -D $DATA -o '-p 54329 -k /tmp' -l $DATA/log start -w" >/dev/null
fi
$PGBIN/pg_isready -h /tmp -p 54329
