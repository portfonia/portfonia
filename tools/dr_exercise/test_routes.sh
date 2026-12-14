#!/usr/bin/env bash
# Linux only. Never bind those addresses in the host namespace.
set -euo pipefail
export kit
kit=$(cd "$(dirname "$0")" && pwd)
exec unshare --user --map-root-user --net bash -seu -o pipefail <<'PROBE'
umask 077
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
t=$(mktemp -d)
cleanup() {
    for job in $(jobs -p); do kill "$job" 2>/dev/null || true; done
    wait || true
    rm -rf -- "$t"
}
trap cleanup EXIT
cd "$t"
export XDG_CONFIG_HOME=$t XDG_DATA_HOME=$t
ip link set lo up
for addr in 100.64.0.10 172.29.81.1 172.29.81.3 172.29.81.4; do
    ip addr add "$addr/32" dev lo
done
nft --check -f "$kit/guard.nft"
python "$kit/prepare.py" dr-20261214-01 "$(( $(date +%s) + 180 ))" 100.64.0.10
export DR_TS_IP=100.64.0.10
[[ ! -e phone.cer && ! -e phone.pem ]]
sed "s|/tls/|$t/tls/|g" "$kit/Caddyfile.dr" > Caddyfile
caddy validate --config Caddyfile
python "$kit/identity.py" &
caddy run --config Caddyfile &
mkdir web
echo ready > web/index.html
python -m http.server 3000 --directory web --bind 172.29.81.4 &
request() { curl --noproxy '*' --max-time 4 --silent --show-error "$@"; }
for i in {1..30}; do
    if request http://100.64.0.10/ 2>/dev/null | grep -qx ready; then break; fi
    sleep 0.2
done
request --fail http://100.64.0.10/ | grep -qx ready
auth=http://100.64.0.10:8443/auth/v1
code() { request -o /dev/null -w '%{http_code}' "$@"; }
for i in {1..30}; do
    if [[ $(code "$auth/user") == 401 ]]; then break; fi
    sleep 0.2
done
[[ $(code "$auth/user") == 401 ]]
[[ $(code -X OPTIONS -H 'Origin: http://100.64.0.10' "$auth/user") == 204 ]]
[[ $(code -X OPTIONS -H 'Origin: http://evil.invalid' "$auth/user") == 403 ]]
[[ $(code -X POST "$auth/recover") == 403 ]]
[[ $(code "$auth/.well-known/jwks.json") == 403 ]]
# Plain HTTP is served only on the Tailscale address, never on the bridge.
[[ $(code --max-time 2 http://172.29.81.1/ || true) == 000 ]]
jwks() {
    request --interface "$1" --resolve issuer.dr.test:443:172.29.81.1 --cacert issuer.pem \
        -o /dev/null -w '%{http_code}' https://issuer.dr.test/auth/v1/.well-known/jwks.json
}
[[ $(jwks 172.29.81.3) == 200 && $(jwks 172.29.81.4) == 403 ]]
# Load the guard and the runtime set elements seal/open add.
nft -f "$kit/guard.nft"
nft add element inet pfdr ts_self '{ 100.64.0.10 }'
nft add element inet pfdr phone '{ 100.64.0.20 }'
nft -f "$kit/relay.nft"
nft add element inet pfdr_relay blocked '{ 192.0.2.90 }'
rules=$(nft list ruleset)
if grep -Eq 'wg-dr|51820|8080' <<<"$rules"; then exit 1; fi
# Tailnet traffic is admitted only from the phone, including established flows.
grep -q 'iifname "tailscale0" ip saddr != @phone drop' <<<"$rules"
grep -q 'oifname "tailscale0" ip daddr != @phone drop' <<<"$rules"
grep -q 'iifname != "tailscale0" tcp dport 22 accept' <<<"$rules"
grep -q 'iifname "tailscale0" tcp dport 22 drop' <<<"$rules"
if grep -q 'ct state established,related accept' <<<"$(nft list chain inet pfdr outbound)"; then exit 1; fi
grep -q 'ip daddr @blocked drop' <<<"$rules"
echo 'Isolated routing checks passed'
PROBE
