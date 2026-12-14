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
ts_ip() { [[ -s ts.ip ]] && cat ts.ip; }
case "${1:-}" in
join)
    # One-use, pre-approved, ephemeral key delivered by the owner. Join before
    # build: the frontend bakes the guest's Tailscale address in at build time.
    # blocked-derp lists relay region IDs hosted on the Portfonia production VM
    # and blocked-relay their IPv4 addresses, both from the controller.
    [[ ! -f deadline && ! -f CLOSED && ! -e ts.ip && -s ts.key && -s blocked-derp && -s blocked-relay ]]
    nft -f relay.nft
    nft add element inet pfdr_relay blocked "{ $(paste -sd, blocked-relay) }"
    tailscale up --auth-key="file:$PWD/ts.key" --hostname="$run" \
        --accept-dns=false --accept-routes=false --ssh=false
    rm -f ts.key
    # Every blocked region must be fully covered, checked region by region.
    if ! tailscale debug derp-map | python3 -c '
import json, sys
derp = json.load(sys.stdin)["Regions"]
blocked = {line.strip() for line in open("blocked-relay") if line.strip()}
for region in (line.strip() for line in open("blocked-derp") if line.strip()):
    nodes = {n["IPv4"] for n in derp[region]["Nodes"] if n.get("IPv4")}
    if not nodes or not nodes <= blocked:
        sys.exit("relay region not fully blocked: " + region)
'; then tailscale logout || true; exit 1; fi
    addr=$(tailscale ip -4)
    [[ $addr =~ ^100\.([6-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+$ ]]
    printf '%s\n' "$addr" >ts.ip
    tailscale status --self --peers=false
    ;;
build)
    [[ ! -f deadline && ! -f CLOSED && -s ts.ip ]]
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
        --build-arg NEXT_PUBLIC_SUPABASE_URL="http://$(ts_ip):8443" \
        --build-arg NEXT_PUBLIC_SUPABASE_ANON_KEY=synthetic source/frontend
    docker --context default image inspect --format '{{.Architecture}} {{.Id}}' \
        postgres:16-alpine redis:7-alpine caddy:2-alpine "$run-api" "$run-web"
    ;;
seal)
    # Pass the NAS ledger's absolute close time, never a fresh window.
    [[ -s controller.deadline && $(<controller.deadline) == "$2" ]]
    systemd-analyze calendar "@$2"
    python3 prepare.py "$run" "${2:?UTC cutoff epoch}" "$(ts_ip)"
    dc config --quiet
    [[ $(dc config --services | sort | xargs) == "backend caddy frontend postgres redis" ]]
    cutoff
    systemd-run --unit=pfdr-expire --on-calendar="@$(<deadline)" --timer-property=AccuracySec=1s \
        /bin/bash /opt/pfdr/p1.sh close
    systemctl is-active --quiet pfdr-expire.timer
    iptables-save >iptables.before
    nft -f guard.nft
    nft add element inet pfdr ts_self "{ $(ts_ip) }"
    nft list set inet pfdr_relay blocked | grep -q elements
    # Only tailscaled may reach the internet, and only the resolver may ask
    # the instance DNS. Containers stay on the forward chain's drop policy.
    nft add rule inet pfdr outbound socket cgroupv2 level 2 '"system.slice/tailscaled.service"' accept
    nft add rule inet pfdr outbound socket cgroupv2 level 2 '"system.slice/systemd-resolved.service"' \
        ip daddr 169.254.169.254 meta l4proto '{ tcp, udp }' th dport 53 accept
    # Allow traffic surviving the earlier nft hook before image INPUT rejects.
    iptables -I INPUT 1 -p udp --dport 41641 -j ACCEPT
    iptables -I INPUT 1 -i tailscale0 -p tcp -m multiport --dports 80,8443 -j ACCEPT
    iptables -I INPUT 1 -i pfdr0 -p tcp -m multiport --dports 443,8443 -j ACCEPT
    iptables -I INPUT 1 -i pfdr0 -p tcp --sport 3000 -m conntrack --ctstate ESTABLISHED -j ACCEPT
    iptables -S INPUT
    # A reboot must not rejoin the tailnet or reopen phone access.
    systemctl disable tailscaled
    tailscale status --self --peers=false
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
    [[ -e restored && ! -e opened && -s phone.ip ]]
    phone=$(<phone.ip)
    [[ $phone =~ ^100\.([6-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+$ && $phone != "$(ts_ip)" ]]
    # A failed or expired open must tear down even if the timer already fired.
    trap 'bash /opt/pfdr/p1.sh close' ERR
    # Admit only the phone's Tailscale address. No certificate, no other peer.
    nft add element inet pfdr phone "{ $phone }"
    sealed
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
        if [[ $(probe "http://$(ts_ip)/api/health") == 200 &&
              $(probe "http://$(ts_ip):8443/auth/v1/user") == 401 ]]; then break; fi
        sleep 1
    done
    [[ $(probe "http://$(ts_ip)/api/health") == 200 ]]
    [[ $(probe "http://$(ts_ip):8443/auth/v1/user") == 401 ]]
    [[ $(probe --cacert issuer.pem --resolve issuer.dr.test:443:172.29.81.1 https://issuer.dr.test/auth/v1/.well-known/jwks.json) == 403 ]]
    sealed
    touch opened
    trap - ERR
    ;;
path)
    # Run while Safari is loading pages so the phone peer is active.
    [[ -e opened && ! -e CLOSED && -s phone.ip ]]
    tailscale status --json | python3 -c '
import json, subprocess, sys
phone = open("phone.ip").read().strip()
peers = [p for p in json.load(sys.stdin)["Peer"].values() if phone in p.get("TailscaleIPs", [])]
if len(peers) != 1 or not peers[0].get("Active"):
    sys.exit("phone peer not active; load a page and retry")
derp = json.loads(subprocess.check_output(["tailscale", "debug", "derp-map"]))["Regions"]
codes = {v["RegionCode"]: k for k, v in derp.items()}
blocked = {line.strip() for line in open("blocked-derp") if line.strip()}
cur, relay = peers[0].get("CurAddr") or "", peers[0].get("Relay") or ""
region = codes.get(relay, "")
if not cur and region in blocked:
    sys.exit("phone traffic uses a blocked relay")
print("phone path:", "direct" if cur else "relay region " + region)
'
    ;;
close)
    touch CLOSED
    # Close ingress even if Docker or the identity service is unavailable.
    exec 9>/run/pfdr-cleanup.lock
    flock 9
    rc=0
    # Phone access first, then leave the tailnet. The key was ephemeral, so the
    # node disappears from the tailnet on logout or after it goes offline.
    if nft list set inet pfdr phone >/dev/null 2>&1; then nft flush set inet pfdr phone || rc=1; fi
    # Leave the tailnet; the ephemeral node then disappears. Already out is fine.
    if tailscale status --json 2>/dev/null | grep -q '"BackendState": *"Running"'; then
        timeout 20 tailscale logout || rc=1
    fi
    if systemctl is-active --quiet pfdr-auth; then
        timeout 15 systemctl stop pfdr-auth || rc=1
    fi
    # Keep the Compose inputs until teardown succeeds so a retry can finish it.
    keep=()
    if [[ -f dr.env ]]; then
        if ! timeout 45 docker --context default compose --project-name "$run" --env-file dr.env -f compose.dr.yml down --volumes --timeout 10; then
            rc=1
            keep=(dr.env api.env)
        fi
    fi
    for f in ts.key phone.password api.env dr.env source.dump source.dump.part subjects.json tls/*.key; do
        [[ " ${keep[*]} " == *" $f "* ]] || rm -f "$f" || rc=1
    done
    # Egress remains blocked through instance termination.
    exit "$rc"
    ;;
*) echo "join | build | seal EPOCH | restore | open | path | close"; exit 2 ;;
esac
