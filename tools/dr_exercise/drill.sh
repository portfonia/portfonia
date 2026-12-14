#!/usr/bin/env bash
# Disposable guest only. Run from the restored Portfonia tree (with its .env):
#   bash /opt/drill/kit/drill.sh /opt/drill/portfonia.dump
set -euo pipefail
dump=$(realpath "${1:?usage: drill.sh DUMP}")
kit=$(dirname "$(realpath "$0")")
[[ -f .env && -f docker-compose.yml && -s $dump ]]
DRILL_TS_IP=$(tailscale ip -4)
export DRILL_TS_IP
dc() { docker compose -f docker-compose.yml -f "$kit/compose.drill.yml" "$@"; }
setting() { sed -n "s/^$1=//p" .env | tail -n 1; }
db_user=$(setting DB_USER); db_user=${db_user:-portfonia}
db_name=$(setting DB_NAME); db_name=${db_name:-portfonia_dev}
sql() { dc exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -U "$db_user" -d "$db_name" -c "$1"; }
stamp() { echo "[i] $(date -u +%FT%TZ) $*"; }

stamp build
dc build backend frontend
stamp database
dc up -d --wait postgres redis
[[ $(sql "select count(*) from pg_tables where schemaname = 'public'") == 0 ]]
dc exec -T postgres pg_restore --exit-on-error --no-owner --no-acl -U "$db_user" -d "$db_name" <"$dump"
# The restored database is checked, never migrated.
heads=$(dc run --rm -T --no-deps backend alembic heads | awk '{print $1}' | sort)
revisions=$(sql "select version_num from alembic_version order by 1")
[[ -n $heads && $heads == "$revisions" ]] || { echo "[ERR] migration revisions differ"; exit 1; }
stamp "users|holdings: $(sql 'select (select count(*) from users), (select count(*) from holdings)')"
stamp application
# --no-deps: migrate, celery-worker, celery-beat and caddy never start.
dc up -d --no-deps backend frontend
code() { curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://$DRILL_TS_IP$1" || true; }
for _ in {1..60}; do [[ $(code /api/health) == 200 ]] && break; sleep 2; done
[[ $(code /api/health) == 200 ]]
[[ $(code /api/holdings) == 401 ]]
stamp "ready: http://$DRILL_TS_IP"
