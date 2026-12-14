#!/usr/bin/env bash
# Only for a new P1 guest. Never install on the controller.
set -Eeuo pipefail
umask 077
cd "$(dirname "$(realpath "$0")")"
[[ $EUID == 0 && $PWD == /opt/pfdr && -f /run/pfdr-target ]] || exit 2
run=$(< /run/pfdr-target)
[[ $run =~ ^dr-[0-9]{8}-[0-9]{2}$ ]] || exit 2
unset DOCKER_CONTEXT DOCKER_HOST COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES
dc() { docker --context default compose --project-name "$run" --env-file dr.env -f compose.dr.yml "$@"; }
cutoff() {
    [[ $(<deadline) =~ ^[0-9]+$ ]] && (( $(date +%s) < $(<deadline) )) && [[ ! -e CLOSED ]]
}
sealed() {
    cutoff
    systemctl is-active --quiet pfdr-expire.timer
    nft list table inet pfdr >/dev/null
}
api_job() { dc run --rm -T --no-deps --pull never backend "$@"; }
sql() { dc exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -U drill -d drill -c "$1"; }
case "${1:-}" in
build)
    [[ ! -f deadline && ! -f CLOSED ]]
    # Only an audited git archive of this revision, no local overrides.
    [[ ! -e source/.env.local && ! -e source/frontend/.env.local ]]
    chmod 0644 fixture.py
    docker --context default pull postgres:16-alpine
    docker --context default pull redis:7-alpine
    docker --context default pull caddy:2-alpine
    docker --context default build -t "$run-api" source/backend
    sed '/^RUN bun run build$/i ENV NEXT_TELEMETRY_DISABLED=1' source/frontend/Dockerfile >Dockerfile.p1
    grep -qx 'ENV NEXT_TELEMETRY_DISABLED=1' Dockerfile.p1
    docker --context default build -f Dockerfile.p1 -t "$run-web" --build-arg BACKEND_URL=http://backend:8000 \
        --build-arg NEXT_PUBLIC_SUPABASE_URL=https://10.77.88.3 \
        --build-arg NEXT_PUBLIC_SUPABASE_ANON_KEY=synthetic source/frontend
    docker --context default image inspect --format '{{.Architecture}} {{.Id}}' \
        postgres:16-alpine redis:7-alpine caddy:2-alpine "$run-api" "$run-web"
    ;;
seal)
    # Pass the NAS ledger's absolute close time, never a fresh window.
    [[ -s controller.deadline && $(<controller.deadline) == "$2" ]]
    systemd-analyze calendar "@$2"
    python3 prepare.py "$run" "${2:?UTC cutoff epoch}"
    dc config --quiet
    [[ $(dc config --services | sort | xargs) == "backend caddy frontend postgres redis" ]]
    cutoff
    systemd-run --unit=pfdr-expire --on-calendar="@$(<deadline)" --timer-property=AccuracySec=1s \
        /bin/bash /opt/pfdr/p1.sh close
    systemctl is-active --quiet pfdr-expire.timer
    iptables-save >iptables.before
    nft -f guard.nft
    # Allow traffic surviving the earlier nft hook before image INPUT rejects.
    iptables -I INPUT 1 -p udp --dport 51820 -j ACCEPT
    iptables -I INPUT 1 -i wg-dr -s 10.77.88.2 -p tcp -m multiport --dports 443,8080 -j ACCEPT
    iptables -I INPUT 1 -i pfdr0 -p tcp --dport 443 -j ACCEPT
    iptables -I INPUT 1 -i pfdr0 -p tcp --sport 3000 -m conntrack --ctstate ESTABLISHED -j ACCEPT
    iptables -S INPUT
    sealed
    ;;
restore)
    sealed
    [[ ! -e restored && ! -e source.dump ]]
    chmod 0644 fixture.py
    [[ $(stat -c %a fixture.py) == 644 ]]
    dc up -d --wait --wait-timeout 90 --no-build --pull never postgres redis
    [[ $(sql "select current_database(),current_user,count(*) from pg_tables where schemaname='public'") == 'drill|drill|0' ]]
    [[ $(dc exec -T redis redis-cli ping) == PONG ]]
    # Migrations run only on the empty synthetic source. Never upgrade the restored target.
    sql "CREATE DATABASE seed"
    dc run --rm -T --no-deps --pull never -e DB_NAME=seed backend alembic upgrade head
    dc run --rm -T --no-deps --pull never -e DB_NAME=seed backend python dr_fixture.py seed <subjects.json
    dc exec -T postgres pg_dump -U drill -Fc seed >source.dump.part
    mv source.dump.part source.dump
    sha256sum source.dump
    sealed
    dc exec -T postgres pg_restore -U drill --exit-on-error --no-owner --no-acl -d drill <source.dump
    revisions=$(sql 'select version_num from alembic_version order by 1')
    heads=$(api_job alembic heads | awk '{print $1}' | sort)
    [[ -n "$heads" && "$heads" == "$revisions" ]]
    [[ $(sql 'select (select count(*) from users),(select count(*) from holdings),(select count(*) from upload_jobs)') == '2|2|0' ]]
    api_job python dr_fixture.py verify <subjects.json
    touch restored
    ;;
open)
    sealed
    [[ -e restored && ! -e opened && -s phone.pub ]]
    # A failed or expired open must tear down even if the timer already fired.
    trap 'bash /opt/pfdr/p1.sh close' ERR
    # One ephemeral peer. No forwarding, gateway, system DNS or default route.
    wg genkey >wg.key
    ip link add wg-dr type wireguard
    ip address add 10.77.88.1/32 dev wg-dr
    ip address add 10.77.88.3/32 dev wg-dr
    wg set wg-dr private-key wg.key listen-port 51820 peer "$(cat phone.pub)" allowed-ips 10.77.88.2/32
    sealed
    ip link set wg-dr up
    ip route add 10.77.88.2/32 dev wg-dr
    wg show wg-dr public-key
    sha256sum phone.cer
    mkdir -m 700 public-cert
    cp phone.cer public-cert/
    systemd-run --unit=pfdr-cert --property=RuntimeMaxSec=300 --working-directory="$PWD/public-cert" \
        /usr/bin/python3 -m http.server 8080 --bind 10.77.88.1
    dc up -d --no-build --pull never --no-deps backend
    for i in {1..60}; do
        if dc exec -T backend python -c 'import urllib.request;urllib.request.urlopen("http://127.0.0.1:8000/health",timeout=2)' 2>/dev/null; then break; fi
        sleep 2
    done
    dc exec -T backend python -c 'import urllib.request;urllib.request.urlopen("http://127.0.0.1:8000/health",timeout=2)'
    dc up -d --no-build --pull never --no-deps frontend
    sealed
    systemd-run --unit=pfdr-auth --working-directory="$PWD" --property=RuntimeMaxSec="$(( $(<deadline) - $(date +%s) ))" \
        /usr/bin/python3 "$PWD/identity.py"
    dc run --rm -T --no-deps --pull never caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
    sealed
    dc up -d --no-build --pull never --no-deps caddy
    dc ps
    dc exec -T backend python - <<'PY'
import urllib.request, urllib.error
try:
    urllib.request.urlopen("http://127.0.0.1:8000/holdings", timeout=5)
except urllib.error.HTTPError as exc:
    if exc.code != 401:
        raise
else:
    raise SystemExit("Anonymous holdings request accepted")
PY
    probe() { curl --noproxy '*' --max-time 4 -s -o /dev/null -w '%{http_code}' "$@"; }
    for i in {1..30}; do
        if [[ $(probe --cacert phone.pem https://10.77.88.1/api/health) == 200 &&
              $(probe --cacert phone.pem https://10.77.88.3/auth/v1/user) == 401 ]]; then break; fi
        sleep 1
    done
    [[ $(probe --cacert phone.pem https://10.77.88.1/api/health) == 200 ]]
    [[ $(probe --cacert phone.pem https://10.77.88.3/auth/v1/user) == 401 ]]
    [[ $(probe --cacert issuer.pem --resolve issuer.dr.test:443:172.29.81.1 https://issuer.dr.test/auth/v1/.well-known/jwks.json) == 403 ]]
    sealed
    touch opened
    trap - ERR
    ;;
close)
    touch CLOSED
    # Close ingress even if Docker or the identity service is unavailable.
    exec 9>/run/pfdr-cleanup.lock
    flock 9
    rc=0
    if ip link show wg-dr >/dev/null 2>&1; then ip link del wg-dr || rc=1; fi
    for service in pfdr-cert pfdr-auth; do
        if systemctl is-active --quiet "$service"; then
            timeout 15 systemctl stop "$service" || rc=1
        fi
    done
    if [[ -f dr.env ]]; then
        timeout 45 docker --context default compose --project-name "$run" --env-file dr.env -f compose.dr.yml down --volumes --timeout 10 || rc=1
    fi
    rm -f wg.key phone.password api.env dr.env source.dump source.dump.part subjects.json tls/*.key || rc=1
    # Egress remains blocked through instance termination.
    exit "$rc"
    ;;
*) echo "build | seal EPOCH | restore | open | close"; exit 2 ;;
esac
