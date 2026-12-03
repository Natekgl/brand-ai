#!/usr/bin/env bash
# Recreate the local throwaway database and apply all migrations.
# Usage: PGHOST=/tmp PGPORT=54329 db/bootstrap_local.sh [dbname]
set -euo pipefail
DB="${1:-brand_ai}"
HERE="$(cd "$(dirname "$0")" && pwd)"
export PGUSER="${PGUSER:-postgres}"
psql -q -v ON_ERROR_STOP=1 -d postgres -c "drop database if exists ${DB} with (force)" -c "create database ${DB}"
for f in "$HERE"/migrations/*.sql "$HERE"/local_tenants.sql; do
  psql -q -v ON_ERROR_STOP=1 -d "$DB" -f "$f"
done
psql -q -d "$DB" -c "revoke connect on database ${DB} from public" \
                 -c "grant connect on database ${DB} to brand_ai_app"
echo "bootstrapped ${DB}"
