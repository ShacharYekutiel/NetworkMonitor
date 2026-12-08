#!/usr/bin/env bash
# [1.9.0] Timeouts of caddy/Caddyfile that bound downloads (audit CSV, config ZIP, assistant
# tables, background-export files of GB size): the adapted JSON config is checked.
# - every server has write_idle_timeout 5m (Caddy's own default, 1m, cut HTTP/2 downloads of
#   clients reading below ~100-170 KB/s or pausing for over a minute), and
#   NETMON_WRITE_IDLE_TIMEOUT from site.env overrides it;
# - nothing bounds a whole response: no server write_timeout, no reverse_proxy
#   response_header_timeout / read_timeout / write_timeout (a GB download takes minutes).
# Usage: tests/test-caddy-timeouts.sh            (the caddy image pinned in compose.yaml, docker)
#        CADDY=/path/to/caddy tests/test-caddy-timeouts.sh   (a local caddy binary)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROD="$(cd "$HERE/.." && pwd)"
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $1"; }
fail() { echo "not ok - $1"; exit 1; }

adapt() { # adapt [VAR=value ...]: the Caddyfile as JSON on stdout
  if [[ -n ${CADDY:-} ]]; then
    env -u NETMON_WRITE_IDLE_TIMEOUT NETMON_FQDN=netmonitor.example.local "$@" \
      "$CADDY" adapt --config "$PROD/caddy/Caddyfile" --adapter caddyfile 2>/dev/null
  else
    local img e=()
    img="$(cd "$PROD" && NETMON_ETC_DIR=/x docker compose -f compose.yaml --env-file release.env config --images | grep '^caddy:')"
    for kv in "$@"; do e+=(-e "$kv"); done
    docker run --rm -e NETMON_FQDN=netmonitor.example.local "${e[@]}" \
      -v "$PROD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
      "$img" caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile 2>/dev/null
  fi
}

# check EXPECTED_NS: prints the offending setting, or nothing
check() {
  python3 -c '
import json, sys
want = int(sys.argv[1])
cfg = json.load(sys.stdin)
bad = []
def walk(o, path):
    if isinstance(o, dict):
        if o.get("handler") == "reverse_proxy":
            t = o.get("transport") or {}
            for k in ("response_header_timeout", "read_timeout", "write_timeout"):
                if t.get(k):
                    bad.append(f"{path}: reverse_proxy {k}={t[k]}")
        for k, v in o.items():
            walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            walk(v, f"{path}[{i}]")
servers = cfg["apps"]["http"]["servers"]
for name, s in servers.items():
    idle, hard = s.get("write_idle_timeout"), s.get("write_timeout")
    if idle != want:
        bad.append(f"{name}: write_idle_timeout={idle}, want {want}")
    if hard:
        bad.append(f"{name}: write_timeout={hard} bounds every download")
    walk(s.get("routes", []), name)
if not any(":443" in str(s.get("listen")) for s in servers.values()):
    bad.append("no server listens on :443")
print("\n".join(bad))
' "$1"
}

out="$(adapt | check $((5 * 60 * 1000000000)))" || fail "caddy adapt / check failed"
[[ -z $out ]] || fail "default timeouts: $out"
ok "every server: write_idle 5m, no write_timeout, no reverse_proxy response/read/write timeout"

out="$(adapt NETMON_WRITE_IDLE_TIMEOUT=12m | check $((12 * 60 * 1000000000)))" || fail "caddy adapt (override) failed"
[[ -z $out ]] || fail "NETMON_WRITE_IDLE_TIMEOUT=12m: $out"
ok "NETMON_WRITE_IDLE_TIMEOUT (site.env) overrides write_idle"

echo "1..$pass"
