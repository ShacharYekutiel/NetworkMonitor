#!/usr/bin/env bash
# [1.9.0] caddy/Caddyfile never asks a CA for a certificate (they come from the internal CA by
# hand, ops/install-cert.sh). Until 1.9.0 the short name `netmonitor`, which shares a site
# block with the hostless `https://`, was put in Caddy's automate list despite the `tls`
# cert/key and Caddy asked Let's Encrypt for it at every start.
# 1. `caddy adapt`: no `automate` names, no automation policies / issuers, and every server
#    has automatic_https.disable_certificates.
# 2. A real start with a throwaway cert: no certificate-obtaining line in the log within a few
#    seconds, the cert from /etc/caddy/tls is served (SNI netmonitor, no SNI), the short name
#    redirects to the FQDN.
# Usage: tests/test-caddy-tls.sh            (the caddy image pinned in compose.yaml, docker)
#        CADDY=/path/to/caddy tests/test-caddy-tls.sh   (a local binary; binds 80 and 443)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROD="$(cd "$HERE/.." && pwd)"
FQDN=netmonitor.example.local
T="$(mktemp -d)"
cid=""
pid=""
cleanup() {
  [[ -n $cid ]] && docker rm -f "$cid" >/dev/null 2>&1
  [[ -n $pid ]] && kill "$pid" 2>/dev/null
  rm -rf "$T"
}
trap cleanup EXIT
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $1"; }
fail() { echo "not ok - $1"; [[ -s $T/caddy.log ]] && tail -n 20 "$T/caddy.log"; exit 1; }

img=""
if [[ -z ${CADDY:-} ]]; then
  img="$(cd "$PROD" && NETMON_ETC_DIR=/x docker compose -f compose.yaml --env-file release.env config --images | grep '^caddy:')"
fi

# --- 1. adapted config
if [[ -n ${CADDY:-} ]]; then
  json="$(NETMON_FQDN=$FQDN HOME="$T" "$CADDY" adapt --config "$PROD/caddy/Caddyfile" --adapter caddyfile 2>/dev/null)"
else
  json="$(docker run --rm -e NETMON_FQDN=$FQDN -v "$PROD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
    "$img" caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null)"
fi
out="$(python3 -c '
import json, sys
cfg = json.load(sys.stdin)
bad = []
tls = cfg["apps"].get("tls") or {}
if (tls.get("certificates") or {}).get("automate"):
    bad.append("certificates.automate: %s" % tls["certificates"]["automate"])
for p in (tls.get("automation") or {}).get("policies") or []:
    bad.append("automation policy: %s" % json.dumps(p))
for name, s in cfg["apps"]["http"]["servers"].items():
    if not (s.get("automatic_https") or {}).get("disable_certificates"):
        bad.append("%s: automatic_https.disable_certificates not set" % name)
print("\n".join(bad))
' <<<"$json")" || fail "caddy adapt failed"
[[ -z $out ]] || fail "certificate automation configured: $out"
ok "adapt: no automate names, no automation policy, disable_certificates on every server"

# --- 2. a real start
mkdir -p "$T/tls" "$T/home"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$FQDN" \
  -addext "subjectAltName=DNS:$FQDN,DNS:netmonitor" \
  -keyout "$T/tls/key.pem" -out "$T/tls/cert.pem" 2>/dev/null
if [[ -n ${CADDY:-} ]]; then
  sed "s#/etc/caddy/tls#$T/tls#g" "$PROD/caddy/Caddyfile" >"$T/Caddyfile"
  HTTPS_PORT=443 HTTP_PORT=80
  NETMON_FQDN=$FQDN HOME="$T/home" XDG_DATA_HOME="$T/home" XDG_CONFIG_HOME="$T/home" \
    "$CADDY" run --config "$T/Caddyfile" --adapter caddyfile >"$T/caddy.log" 2>&1 &
  pid=$!
else
  HTTPS_PORT=18443 HTTP_PORT=18080
  cid="$(docker run -d -e NETMON_FQDN=$FQDN -p 127.0.0.1:$HTTPS_PORT:443 -p 127.0.0.1:$HTTP_PORT:80 \
    -v "$PROD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" -v "$T/tls:/etc/caddy/tls:ro" "$img")"
fi
C=(curl --noproxy '*' -s -o /dev/null --max-time 5)
up=""
for _ in $(seq 40); do
  if "${C[@]}" --resolve "$FQDN:$HTTPS_PORT:127.0.0.1" --cacert "$T/tls/cert.pem" "https://$FQDN:$HTTPS_PORT/"; then up=1; break; fi
  sleep 0.5
done
# a 502 from the absent app is fine: TLS with our cert worked
[[ -n $up ]] || { [[ -n $cid ]] && docker logs "$cid" >"$T/caddy.log" 2>&1; fail "caddy did not serve https://$FQDN with the cert from /etc/caddy/tls"; }
sleep 5 # an ACME attempt is logged within a second or two of the start
[[ -n $cid ]] && docker logs "$cid" >"$T/caddy.log" 2>&1
if grep -Ei 'obtaining certificate|tls\.obtain|acme|certificate maintenance.*managed|issuer' "$T/caddy.log" | grep -v '"stopped background certificate maintenance"' >"$T/acme.txt"; then
  fail "the log shows certificate automation: $(head -n 3 "$T/acme.txt")"
fi
ok "start: no certificate-obtaining / ACME line in the log"

code="$("${C[@]}" -w '%{http_code} %{redirect_url}' --resolve "netmonitor:$HTTPS_PORT:127.0.0.1" --cacert "$T/tls/cert.pem" "https://netmonitor:$HTTPS_PORT/x")"
[[ $code == "301 https://$FQDN/x" ]] || fail "https://netmonitor -> $code"
ok "https://netmonitor (our cert) redirects to https://$FQDN"

# the cert has no IP SAN (-k); what matters is that a handshake without SNI gets a cert
code="$("${C[@]}" -w '%{http_code} %{redirect_url}' -k "https://127.0.0.1:$HTTPS_PORT/y")"
[[ $code == "301 https://$FQDN/y" ]] || fail "https://<ip> (no SNI) -> $code"
ok "no SNI (IP address) is served and redirected"

echo "1..$pass"
