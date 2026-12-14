#!/usr/bin/env bash
# Run only via pg_virtualenv on a development host. No Docker, live DB or live env.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
[[ -f ${PG_CLUSTER_CONF_ROOT:?}/16/regress/.by_pg_virtualenv ]]
[[ ${PGHOST:?} == localhost && ${PGPORT:?} != 5432 ]]
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
cd "$temp"
python "$here/prepare.py" dr-20261214-01 "$(( $(date +%s) + 300 ))" 100.64.0.10
set -a
source api.env
source dr.env
set +a
export DB_HOST=localhost DB_PORT="$PGPORT" DB_USER=drill REDIS_HOST=localhost
export SUPABASE_URL=https://issuer.dr.test
export PYTHONPATH="$here/../../backend"
psql -X -v ON_ERROR_STOP=1 -d postgres <<SQL
CREATE ROLE drill LOGIN PASSWORD '$DB_PASSWORD';
CREATE DATABASE seed OWNER drill;
CREATE DATABASE drill OWNER drill;
SQL
cd "$PYTHONPATH"
DB_NAME=seed python -m alembic upgrade head
DB_NAME=seed python "$here/fixture.py" seed <"$temp/subjects.json"
pg_dump -Fc seed >"$temp/source.dump"
PGPASSWORD="$DB_PASSWORD" pg_restore -U drill --exit-on-error --no-acl --no-owner -d drill <"$temp/source.dump"
[[ $(psql -XAt -d drill -c 'select (select count(*) from users),(select count(*) from holdings),(select count(*) from upload_jobs)') == '2|2|0' ]]
DB_NAME=drill python "$here/fixture.py" verify <"$temp/subjects.json"
[[ $(psql -XAt -d drill -c 'select version_num from alembic_version order by 1') == "$(DB_NAME=drill python -m alembic heads | awk '{print $1}' | sort)" ]]
