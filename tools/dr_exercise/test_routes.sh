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
for addr in 10.77.88.1 10.77.88.3 172.29.81.1 172.29.81.3 172.29.81.4; do
    ip addr add "$addr/32" dev lo
done
nft --check -f "$kit/guard.nft"
python "$kit/prepare.py" dr-20261214-01 "$(( $(date +%s) + 180 ))"
sed "s|/tls/|$t/tls/|g" "$kit/Caddyfile.dr" > Caddyfile
caddy validate --config Caddyfile
python "$kit/identity.py" &
caddy run --config Caddyfile &
mkdir web
echo ready > web/index.html
python -m http.server 3000 --directory web --bind 172.29.81.4 &
request() { curl --noproxy '*' --max-time 4 --silent --show-error "$@"; }
for i in {1..30}; do
    if request --cacert phone.pem https://10.77.88.1/ 2>/dev/null | grep -qx ready; then break; fi
    sleep 0.2
done
request --fail --cacert phone.pem https://10.77.88.1/ | grep -qx ready
auth=https://10.77.88.3/auth/v1
code() { request --cacert phone.pem -o /dev/null -w '%{http_code}' "$@"; }
for i in {1..30}; do
    if [[ $(code "$auth/user") == 401 ]]; then break; fi
    sleep 0.2
done
[[ $(code "$auth/user") == 401 ]]
[[ $(code -X OPTIONS -H 'Origin: https://10.77.88.1' "$auth/user") == 204 ]]
[[ $(code -X POST "$auth/recover") == 403 ]]
[[ $(code "$auth/.well-known/jwks.json") == 403 ]]
jwks() {
    request --interface "$1" --resolve issuer.dr.test:443:172.29.81.1 --cacert issuer.pem \
        -o /dev/null -w '%{http_code}' https://issuer.dr.test/auth/v1/.well-known/jwks.json
}
[[ $(jwks 172.29.81.3) == 200 && $(jwks 172.29.81.4) == 403 ]]
echo 'Isolated TLS and routing checks passed'
PROBE
