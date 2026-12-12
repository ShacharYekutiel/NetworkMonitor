#!/usr/bin/env bash
# One-command E2E run: fresh DB + built SPA + netmon serve + simulators -> Playwright -> teardown.
#
#   tests/e2e/run.sh [playwright args...]      e.g. tests/e2e/run.sh specs/04-http-alert.spec.ts
#
# Environment (all optional):
#   PG_ADMIN_URL   postgresql://postgres:postgres@localhost:5432/postgres  (needs CREATE DATABASE)
#   SKIP_BUILD=1   do not rebuild the frontend (use the existing backend/netmon/static or frontend/dist)
#   KEEP_DB=1      keep the e2e database after the run
#   SCREENSHOT_DIR where the screenshot spec writes PNGs (default tests/e2e/test-results/screenshots)
#   NETMON_DISABLE_TIMESCALE=1  run the backend in fallback mode
#   NETMON_TEST_MODE is always 1 here (PUT /api/test/clock, docs/api.md [2b-1] Test clock).
#   NETMON_TEST_PTR_FILE=tests/sim/ports/ptr.json ([2b-2] reverse DNS test hook, no DNS stub needed).
#   Specs can restart the backend with $BACKEND_RESTART (same DB, data dir, port and env; waits for
#   /api/health; "$BACKEND_RESTART --to REV" also runs "netmon migrate --to REV" while the server is stopped)
#   and control single lab components with "$LAB_SH swap|kill|revive NAME" (LAB_DIR exported).
#   [2b-3] (docs/architecture.md §12.14) receivers listen on free ports: NETMON_TRAP_PORT=$TRAP_PORT (udp),
#   NETMON_SYSLOG_PORT=$SYSLOG_PORT (udp+tcp), NETMON_INGEST_HOST=127.0.0.1. Simulators: fake AD
#   (tests/sim/ldap/fake_ad.py: LDAPS $LDAP_LDAPS_PORT, StartTLS $LDAP_PLAIN_PORT, control $LDAP_CONTROL_URL; a
#   second instance with the wrong-name certificate on $LDAP_WRONG_PORT; $LDAP_DEAD_PORT has no listener),
#   SIEM sink (tests/sim/ingest/siem_sink.py, $SIEM_UDP_PORT/$SIEM_TCP_PORT/$SIEM_TLS_PORT, $SIEM_CONTROL_URL),
#   Teams mock (tests/sim/teams_mock.py, https://localhost:$TEAMS_PORT, $TEAMS_CONTROL_URL). Test CA:
#   $CERTS_DIR/ca.pem, trusted by the backend through NETMON_EXTRA_CA_FILE.
#   LAB_EXTERNAL=1 do not start the Phase 2a discovery lab (tests/sim/lab.sh); use one that is already
#                  running (TELEGRAM_MOCK_URL, default http://127.0.0.1:18081)
#   E2E_PHASE3=0   do not start the phase-3 simulators (default 1; docs/architecture.md §13.11):
#                  SSH device lab (tests/sim/ssh/fake_device.py --lab, 127.0.0.111-.122 tcp/8022, control
#                  $SSH_SIM_URL), SMTP sink ($SMTP_PORT, $SMTP_SINK_URL), OIDC mock IdP ($OIDC_MOCK_URL ->
#                  NETMON_OIDC_AUTHORITY), MIT KDC when krb5kdc exists ($KDC_DIR, $KRB5_CONFIG), free UDP ports
#                  for flows ($NETFLOW_PORT, $IPFIX_PORT, $SFLOW_PORT). The 2b-3 fake AD, Teams mock, CA and
#                  syslog/trap ports are shared (aliases for lib/lab3.ts: LDAPS_PORT, TEAMS_MOCK_PORT,
#                  FAKE_AD_URL, FAKE_AD_CA).
#   E2E_PHASE3B=0  do not start the phase-3b Bedrock mock (default 1; docs/architecture.md §14.11):
#                  tests/sim/bedrock/mock_bedrock.py on $BEDROCK_URL (http) and $BEDROCK_HTTPS_URL (TLS with the
#                  test PKI in $BEDROCK_PKI, whose trust.pem is appended to NETMON_EXTRA_CA_FILE); request log
#                  copied to test-results/logs/bedrock.jsonl. The backend gets AWS_EC2_METADATA_SERVICE_ENDPOINT
#                  pointing at the mock and runs WITHOUT inherited AWS_* credentials / container URIs.
#                  [1.10.0] part 2: the same mock serves the VPC Flow Logs stubs (S3 path style, CloudWatch Logs,
#                  EC2 DescribeFlowLogs; tests/sim/aws/mock_*.py), configured per spec through
#                  $BEDROCK_URL/_flowlogs (fixtures built at test time by tests/sim/aws/flowlogs/build.py, see
#                  mock_flowlogs_control.py). NetworkMonitor reaches them only through a connection's s3 / logs /
#                  ec2 endpoint overrides (the read-only flow-log transport); specs 100 / 101, lib/flowlogs.ts.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="${PY:-$ROOT/backend/.venv/bin/python}"
NETMON="${NETMON:-$ROOT/backend/.venv/bin/netmon}"
PG_ADMIN_URL="${PG_ADMIN_URL:-postgresql://postgres:postgres@localhost:5432/postgres}"

# Free ports for the simulators and the backend. They are picked BELOW the ephemeral range (32768-60999):
# a port the kernel handed out for bind(0) and released again can be taken by any outgoing connection
# (Postgres, SNMP, DNS, HTTP clients) before the simulator binds it, which made e.g. the OIDC mock (started
# late) fail with "address in use". Picks are remembered in $WORK/ports so no two components get the same
# port. Kind: tcp, udp, or both (syslog listens on UDP and TCP with one number).
free_port() { "$PY" - "$1" "$WORK/ports" <<'EOF'
import random, socket, sys
kind, used_file = sys.argv[1], sys.argv[2]
try:
    used = set(open(used_file).read().split())
except FileNotFoundError:
    used = set()
types = {"tcp": [socket.SOCK_STREAM], "udp": [socket.SOCK_DGRAM], "both": [socket.SOCK_STREAM, socket.SOCK_DGRAM]}[kind]
while True:
    p = random.randint(20000, 32000)
    if str(p) in used:
        continue
    socks = []
    try:
        for t in types:
            s = socket.socket(socket.AF_INET, t)
            socks.append(s)
            s.bind(("127.0.0.1", p))
    except OSError:
        continue
    finally:
        for s in socks:
            s.close()
    with open(used_file, "a") as f:
        f.write(f"{p}\n")
    print(p)
    break
EOF
}

TAG="$(date +%s)_$$"
# [1.8.1] the setup token of this run (NETMON_SETUP_TOKEN of the backend; the specs read E2E_SETUP_TOKEN)
E2E_SETUP_TOKEN="${E2E_SETUP_TOKEN:-e2e-setup-$TAG}"
DB="netmon_e2e_${TAG}"
WORK="$(mktemp -d -t netmon-e2e-XXXXXX)"
LOGS="$HERE/test-results/logs"
mkdir -p "$LOGS"
APP_PORT="$(free_port tcp)"
HTTP_PORT="$(free_port tcp)"
HOOK_PORT="$(free_port tcp)"
SNMP_PORT="$(free_port udp)"
TELEGRAM_PORT="$(free_port tcp)"
# [2b-3]
TRAP_PORT="$(free_port udp)"
SYSLOG_PORT="$(free_port both)"
LDAP_LDAPS_PORT="$(free_port tcp)"; LDAP_PLAIN_PORT="$(free_port tcp)"; LDAP_CONTROL_PORT="$(free_port tcp)"
LDAP_WRONG_PORT="$(free_port tcp)"; LDAP_DEAD_PORT="$(free_port tcp)"
SIEM_UDP_PORT="$(free_port udp)"; SIEM_TCP_PORT="$(free_port tcp)"; SIEM_TLS_PORT="$(free_port tcp)"
SIEM_CONTROL_PORT="$(free_port tcp)"; TEAMS_PORT="$(free_port tcp)"; TEAMS_CONTROL_PORT="$(free_port tcp)"
CERTS_DIR="$WORK/certs"
LAB_DIR="$WORK/lab"
E2E_PHASE3="${E2E_PHASE3:-1}"
if [ "$E2E_PHASE3" = "1" ]; then
  # flow sockets open only when the feature is turned on (minutes later); free_port keeps them out of the
  # ephemeral range, so outgoing SNMP/DNS sockets cannot grab them in the meantime
  NETFLOW_PORT="$(free_port udp)"; IPFIX_PORT="$(free_port udp)"; SFLOW_PORT="$(free_port udp)"
  SSH_CTL_PORT="$(free_port tcp)"; SMTP_PORT="$(free_port tcp)"; SMTP_HTTP_PORT="$(free_port tcp)"
  OIDC_PORT="$(free_port tcp)"
fi
E2E_PHASE3B="${E2E_PHASE3B:-1}"
if [ "$E2E_PHASE3B" = "1" ]; then
  BEDROCK_PORT="$(free_port tcp)"; BEDROCK_HTTPS_PORT="$(free_port tcp)"
fi
DB_URL="$("$PY" - "$PG_ADMIN_URL" "$DB" <<'EOF'
import sys
from urllib.parse import urlsplit, urlunsplit
p = urlsplit(sys.argv[1]); print(urlunsplit((p.scheme, p.netloc, "/" + sys.argv[2], p.query, "")))
EOF
)"

PIDS=()
cleanup() {
  local rc=$?
  if [ -f "$WORK/backend.pid" ]; then kill "$(cat "$WORK/backend.pid")" 2>/dev/null || true; fi
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null || true; done
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && wait "$pid" 2>/dev/null || true; done
  if [ "${LAB_EXTERNAL:-0}" != "1" ]; then
    LAB_DIR="$LAB_DIR" "$ROOT/tests/sim/lab.sh" stop >/dev/null 2>&1 || true
    mkdir -p "$LOGS/lab" && cp "$LAB_DIR"/logs/*.log "$LOGS/lab/" 2>/dev/null || true
  fi
  if [ "${KEEP_DB:-0}" != "1" ]; then
    "$PY" - "$PG_ADMIN_URL" "$DB" <<'EOF' || true
import asyncio, sys, asyncpg
async def main():
    c = await asyncpg.connect(sys.argv[1])
    await c.execute(f'DROP DATABASE IF EXISTS "{sys.argv[2]}" WITH (FORCE)')
    await c.close()
asyncio.run(main())
EOF
  fi
  if [ -f "$WORK/p3/kdc/kdc.pid" ]; then kill "$(cat "$WORK/p3/kdc/kdc.pid")" 2>/dev/null || true; fi
  # [grouping] outages of the 1.8.0 specs are iptables rules (comment netmon-e2e-grp); never leave one behind
  if command -v iptables >/dev/null 2>&1; then
    iptables -w -S OUTPUT 2>/dev/null | grep -- '--comment netmon-e2e-grp' | sed 's/^-A /-D /' \
      | while read -r rule; do eval "iptables -w $rule" 2>/dev/null || true; done || true
  fi
  pkill -f "tests/sim/grouping_lab.py" 2>/dev/null || true
  rm -rf "$WORK"
  echo "e2e: logs in $LOGS (exit $rc)"
  exit $rc
}
trap cleanup EXIT INT TERM

echo "e2e: database $DB"
"$PY" - "$PG_ADMIN_URL" "$DB" <<'EOF'
import asyncio, sys, asyncpg
async def main():
    c = await asyncpg.connect(sys.argv[1])
    await c.execute(f'CREATE DATABASE "{sys.argv[2]}"')
    await c.close()
asyncio.run(main())
EOF

if [ "${SKIP_BUILD:-0}" != "1" ]; then
  echo "e2e: building frontend"
  (cd "$ROOT/frontend" && npm run --silent build:copy) >"$LOGS/frontend-build.log" 2>&1 \
    || { cat "$LOGS/frontend-build.log"; exit 1; }
  # copy-dist.mjs wipes backend/netmon/static including the tracked .gitkeep; restore it.
  touch "$ROOT/backend/netmon/static/.gitkeep"
fi

echo "e2e: simulators (snmp udp/$SNMP_PORT, http :$HTTP_PORT, webhook :$HOOK_PORT)"
"$PY" "$ROOT/tests/sim/snmp_agent.py" --port "$SNMP_PORT" >"$LOGS/snmpsim.log" 2>&1 & PIDS+=($!)
"$PY" "$ROOT/tests/sim/http_target.py" --port "$HTTP_PORT" >"$LOGS/http_target.log" 2>&1 & PIDS+=($!)
"$PY" "$ROOT/tests/sim/webhook_receiver.py" --port "$HOOK_PORT" --out "$WORK/webhooks.jsonl" \
  >"$LOGS/webhook_receiver.log" 2>&1 & PIDS+=($!)

# [2b-3] test PKI + fake AD (x2), SIEM sink, Teams mock (docs/architecture.md §12.14)
"$PY" "$ROOT/tests/sim/ldap/make_certs.py" "$CERTS_DIR" >/dev/null
echo "e2e: 2b-3 sims (fake AD ldaps :$LDAP_LDAPS_PORT starttls :$LDAP_PLAIN_PORT, siem :$SIEM_TCP_PORT, teams :$TEAMS_PORT)"
"$PY" "$ROOT/tests/sim/ldap/fake_ad.py" --certs "$CERTS_DIR" --ldaps-port "$LDAP_LDAPS_PORT" \
  --ldap-port "$LDAP_PLAIN_PORT" --control-port "$LDAP_CONTROL_PORT" --record "$WORK/ldap-binds.jsonl" \
  >"$LOGS/fake_ad.log" 2>&1 & PIDS+=($!)
"$PY" "$ROOT/tests/sim/ldap/fake_ad.py" --certs "$CERTS_DIR" --ldaps-port "$LDAP_WRONG_PORT" --ldap-port -1 \
  --wrong-cert >"$LOGS/fake_ad_wrong.log" 2>&1 & PIDS+=($!)
"$PY" "$ROOT/tests/sim/ingest/siem_sink.py" --certs "$CERTS_DIR" --udp-port "$SIEM_UDP_PORT" --tcp-port "$SIEM_TCP_PORT" \
  --tls-port "$SIEM_TLS_PORT" --control-port "$SIEM_CONTROL_PORT" --out "$WORK/siem.jsonl" \
  >"$LOGS/siem_sink.log" 2>&1 & PIDS+=($!)
"$PY" "$ROOT/tests/sim/teams_mock.py" --certs "$CERTS_DIR" --port "$TEAMS_PORT" --control-port "$TEAMS_CONTROL_PORT" \
  --out "$WORK/teams.jsonl" >"$LOGS/teams_mock.log" 2>&1 & PIDS+=($!)

# Phase 2a discovery lab: snmpsim agents on 127.0.0.21-24:1161, HTTP host 127.0.0.25:8080, printer
# tcp/9100, Telegram Bot API mock (docs/architecture.md §9.6), plus the Phase 2b-1 lab (§10.4): toggle
# HTTP targets 127.0.0.31-36:8080, fingerprint hosts 127.0.0.41-49/61-67, HPE/LLDP snmpsim 127.0.0.51-54.
# Phase 2b-2 (§11.6): port sims 127.0.0.81-86, vendor sims 127.0.0.71-73, synthetic 127.0.0.101-110.
# Fixed addresses, so only one lab per box.
if [ "${LAB_EXTERNAL:-0}" != "1" ]; then
  echo "e2e: discovery lab (tests/sim/lab.sh, telegram mock :$TELEGRAM_PORT)"
  LAB_DIR="$LAB_DIR" LAB_GENERIC=0 TELEGRAM_PORT="$TELEGRAM_PORT" PY="$PY" \
    "$ROOT/tests/sim/lab.sh" start >"$LOGS/lab.log" 2>&1 || { cat "$LOGS/lab.log"; exit 1; }
  TELEGRAM_MOCK_URL="http://127.0.0.1:$TELEGRAM_PORT"
else
  TELEGRAM_MOCK_URL="${TELEGRAM_MOCK_URL:-http://127.0.0.1:18081}"
fi

P3_ENV=""
if [ "$E2E_PHASE3" = "1" ]; then
  echo "e2e: phase-3 simulators (ssh lab ctl :$SSH_CTL_PORT, smtp :$SMTP_PORT, oidc :$OIDC_PORT; fake AD/Teams shared with 2b-3)"
  P3="$WORK/p3"; mkdir -p "$P3"
  "$PY" "$ROOT/tests/sim/ssh/fake_device.py" --lab --state-dir "$P3/ssh" --control-port "$SSH_CTL_PORT" \
    >"$LOGS/ssh_sim.log" 2>&1 & PIDS+=($!)
  "$PY" "$ROOT/tests/sim/smtp_sink.py" --smtp-port "$SMTP_PORT" --http-port "$SMTP_HTTP_PORT" --out "$P3/mails.jsonl" \
    >"$LOGS/smtp_sink.log" 2>&1 & PIDS+=($!)
  "$PY" "$ROOT/tests/sim/oidc/mock_idp.py" --port "$OIDC_PORT" >"$LOGS/oidc_mock.log" 2>&1 & PIDS+=($!)
  KDC_DIR=""
  if command -v krb5kdc >/dev/null 2>&1 || [ -x /usr/sbin/krb5kdc ]; then
    if "$ROOT/tests/sim/kdc/setup_kdc.sh" start "$P3/kdc" >"$P3/kdc.env" 2>"$LOGS/kdc.log"; then
      KDC_DIR="$P3/kdc"
    else
      echo "e2e: KDC failed to start (spec 56 will skip); see $LOGS/kdc.log"
    fi
  fi
  P3_ENV="export NETMON_NETFLOW_PORT=$NETFLOW_PORT NETMON_IPFIX_PORT=$IPFIX_PORT NETMON_SFLOW_PORT=$SFLOW_PORT NETMON_FLOW_HOST=127.0.0.1
export NETMON_OIDC_AUTHORITY=http://127.0.0.1:$OIDC_PORT"
fi

EXTRA_CA_FILES="$CERTS_DIR/ca.pem"
P3B_ENV=""
if [ "$E2E_PHASE3B" = "1" ]; then
  echo "e2e: phase-3b Bedrock mock (http :$BEDROCK_PORT, https :$BEDROCK_HTTPS_PORT)"
  BEDROCK_PKI="$WORK/bedrock-pki"
  "$PY" "$ROOT/tests/sim/bedrock/pki.py" "$BEDROCK_PKI" >/dev/null
  "$PY" "$ROOT/tests/sim/bedrock/mock_bedrock.py" --port "$BEDROCK_PORT" --https-port "$BEDROCK_HTTPS_PORT" \
    --pki "$BEDROCK_PKI" --log "$WORK/bedrock.jsonl" >"$LOGS/bedrock_mock.log" 2>&1 & PIDS+=($!)
  EXTRA_CA_FILES="$CERTS_DIR/ca.pem:$BEDROCK_PKI/trust.pem"
  P3B_ENV="export AWS_EC2_METADATA_SERVICE_ENDPOINT=http://127.0.0.1:$BEDROCK_PORT"
fi

echo "e2e: netmon serve on :$APP_PORT (NETMON_TEST_MODE=1)"
# The backend runs from a script so specs can restart it ($BACKEND_RESTART, used by the escalation
# persistence spec). The current pid is in $WORK/backend.pid; the log is appended across restarts.
cat >"$WORK/backend.sh" <<BACKEND_EOF
#!/usr/bin/env bash
export DATABASE_URL="$DB_URL" NETMON_DATA_DIR="$WORK/data" NETMON_HOST=127.0.0.1 NETMON_PORT="$APP_PORT"
export NETMON_LOG_LEVEL=info NETMON_TELEGRAM_API_BASE="$TELEGRAM_MOCK_URL" NETMON_TEST_MODE=1
export NETMON_TEST_PTR_FILE="$ROOT/tests/sim/ports/ptr.json"
export NETMON_TRAP_PORT="$TRAP_PORT" NETMON_SYSLOG_PORT="$SYSLOG_PORT" NETMON_SYSLOG_TCP_PORT="$SYSLOG_PORT"
export NETMON_INGEST_HOST=127.0.0.1 NETMON_EXTRA_CA_FILE="$EXTRA_CA_FILES"
# [1.8.1] the one-time setup token is ON, as on a real installation; its value is preset and known to the
# specs (E2E_SETUP_TOKEN): the wizard (spec 01) and ensureSetup enter it (docs/release-notes-1.8.1-security.md)
export NETMON_SETUP_TOKEN_REQUIRED=\${NETMON_SETUP_TOKEN_REQUIRED:-1}
export NETMON_SETUP_TOKEN="$E2E_SETUP_TOKEN"
# [3b] deterministic AWS default chain: nothing inherited from the shell (the mock IMDS is the only source)
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE AWS_CONTAINER_CREDENTIALS_FULL_URI \
  AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_AUTHORIZATION_TOKEN AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE \
  AWS_EC2_METADATA_DISABLED
$P3_ENV
$P3B_ENV
# [profiles] with arguments it runs that netmon command instead (e.g. "migrate --to 0018") with the same env
exec "$NETMON" "\${@:-serve}" >>"$LOGS/backend.log" 2>&1
BACKEND_EOF
cat >"$WORK/restart_backend.sh" <<RESTART_EOF
#!/usr/bin/env bash
# Stops the e2e backend (SIGTERM, graceful) and starts it again; exits 0 once /api/health answers.
set -u
pid=\$(cat "$WORK/backend.pid" 2>/dev/null || true)
if [ -n "\$pid" ]; then
  kill -TERM "\$pid" 2>/dev/null || true
  for _ in \$(seq 1 100); do kill -0 "\$pid" 2>/dev/null || break; sleep 0.2; done
  kill -KILL "\$pid" 2>/dev/null || true
fi
echo "=== e2e: backend restart \$(date -u +%FT%TZ) ===" >>"$LOGS/backend.log"
# [profiles] optional: "restart_backend.sh --to REV" runs "netmon migrate --to REV" while the server is stopped
# (spec 98: downgrade, then the restart upgrades to head again, as an operator's upgrade does)
if [ \$# -gt 0 ]; then
  echo "=== e2e: netmon migrate \$* ===" >>"$LOGS/backend.log"
  if ! bash "$WORK/backend.sh" migrate "\$@" </dev/null; then
    # the reason on stderr (it is in backend.log only otherwise); the backend still comes back (serve
    # upgrades to head again), so one refused downgrade does not take the following specs down with it
    echo "netmon migrate \$* failed:" >&2
    tail -n 15 "$LOGS/backend.log" >&2
    migrate_failed=1
  fi
fi
bash "$WORK/backend.sh" </dev/null >/dev/null 2>&1 &
echo \$! >"$WORK/backend.pid"
for _ in \$(seq 1 120); do
  curl -fsS -o /dev/null "http://127.0.0.1:$APP_PORT/api/health" 2>/dev/null && exit "\${migrate_failed:-0}"
  sleep 0.5
done
echo "backend did not come back" >&2; exit 1
RESTART_EOF
chmod +x "$WORK/backend.sh" "$WORK/restart_backend.sh"
: >"$LOGS/backend.log"
bash "$WORK/backend.sh" </dev/null >/dev/null 2>&1 &
echo $! >"$WORK/backend.pid"

wait_for() { # name, command...
  local name=$1; shift
  for _ in $(seq 1 120); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep 0.5
  done
  echo "e2e: $name did not become ready"; tail -n 50 "$LOGS"/*.log; exit 1
}
wait_for backend curl -fsS "http://127.0.0.1:$APP_PORT/api/health"
wait_for http_target curl -fsS "http://127.0.0.1:$HTTP_PORT/health"
wait_for webhook_receiver curl -fsS "http://127.0.0.1:$HOOK_PORT/health"
wait_for snmpsim grep -q READY "$LOGS/snmpsim.log"
wait_for fake_ad grep -q READY "$LOGS/fake_ad.log"
wait_for fake_ad_wrong grep -q READY "$LOGS/fake_ad_wrong.log"
wait_for siem_sink grep -q READY "$LOGS/siem_sink.log"
wait_for teams_mock grep -q READY "$LOGS/teams_mock.log"
if [ "$E2E_PHASE3B" = "1" ]; then
  wait_for bedrock_mock grep -q READY "$LOGS/bedrock_mock.log"
fi
if [ "$E2E_PHASE3" = "1" ]; then
  wait_for ssh_sim curl -fsS "http://127.0.0.1:$SSH_CTL_PORT/health"
  wait_for smtp_sink curl -fsS "http://127.0.0.1:$SMTP_HTTP_PORT/health"
  wait_for oidc_mock curl -fsS "http://127.0.0.1:$OIDC_PORT/health"
fi

if [ ! -d "$HERE/node_modules/@playwright/test" ]; then
  (cd "$HERE" && npm install --silent)
fi

export BASE_URL="http://127.0.0.1:$APP_PORT" E2E_SETUP_TOKEN
export SNMP_PORT HTTP_TARGET_URL="http://127.0.0.1:$HTTP_PORT" WEBHOOK_URL="http://127.0.0.1:$HOOK_PORT"
export SCREENSHOT_DIR="${SCREENSHOT_DIR:-$HERE/test-results/screenshots}"
export TELEGRAM_MOCK_URL DISCOVERY_SNMP_PORT=1161 BACKEND_LOG="$LOGS/backend.log" SIM_DIR="$ROOT/tests/sim" PY
export BACKEND_RESTART="$WORK/restart_backend.sh" LAB_SH="$ROOT/tests/sim/lab.sh" LAB_DIR TELEGRAM_PORT
export QA2B1_SHOT_DIR="${QA2B1_SHOT_DIR:-$SCREENSHOT_DIR/qa-2b1}"
export QA2B2_SHOT_DIR="${QA2B2_SHOT_DIR:-$SCREENSHOT_DIR/qa-2b2}"
# [2b-2] specs write user template files into ${NETMON_DATA_DIR}/templates and reload (spec 34).
export E2E_DATA_DIR="$WORK/data"
# [2b-3]
export TRAP_PORT SYSLOG_PORT CERTS_DIR LDAP_LDAPS_PORT LDAP_PLAIN_PORT LDAP_WRONG_PORT LDAP_DEAD_PORT
export LDAP_CONTROL_URL="http://127.0.0.1:$LDAP_CONTROL_PORT" SIEM_UDP_PORT SIEM_TCP_PORT SIEM_TLS_PORT
export SIEM_CONTROL_URL="http://127.0.0.1:$SIEM_CONTROL_PORT" TEAMS_PORT TEAMS_CONTROL_URL="http://127.0.0.1:$TEAMS_CONTROL_PORT"
export QA2B3_SHOT_DIR="${QA2B3_SHOT_DIR:-$SCREENSHOT_DIR/qa-2b3}"
export QA3_SHOT_DIR="${QA3_SHOT_DIR:-$SCREENSHOT_DIR/qa-3}"
if [ "$E2E_PHASE3" = "1" ]; then
  # the fake AD, Teams mock and CA of the 2b-3 block are shared with the phase-3 specs (lib/lab3.ts names)
  export NETFLOW_PORT IPFIX_PORT SFLOW_PORT SMTP_PORT LDAPS_PORT="$LDAP_LDAPS_PORT" TEAMS_MOCK_PORT="$TEAMS_PORT"
  export SSH_SIM_URL="http://127.0.0.1:$SSH_CTL_PORT" SMTP_SINK_URL="http://127.0.0.1:$SMTP_HTTP_PORT"
  export OIDC_MOCK_URL="http://127.0.0.1:$OIDC_PORT"
  export FAKE_AD_URL="http://127.0.0.1:$LDAP_CONTROL_PORT" FAKE_AD_CA="$CERTS_DIR/ca.pem" P3_DIR="$P3"
  if [ -n "$KDC_DIR" ]; then
    export KDC_DIR KRB5_CONFIG="$KDC_DIR/krb5.conf" KDC_KEYTAB="$KDC_DIR/http.keytab"
  fi
fi
if [ "$E2E_PHASE3B" = "1" ]; then
  export BEDROCK_URL="http://127.0.0.1:$BEDROCK_PORT" BEDROCK_HTTPS_URL="https://localhost:$BEDROCK_HTTPS_PORT" BEDROCK_PKI
  export QA3B_SHOT_DIR="${QA3B_SHOT_DIR:-$SCREENSHOT_DIR/qa-3b}"
fi
echo "e2e: running playwright against $BASE_URL"
set +e
(cd "$HERE" && npx playwright test "$@")
rc=$?
set -e
cp "$WORK/webhooks.jsonl" "$LOGS/webhooks.jsonl" 2>/dev/null || true
for f in ldap-binds.jsonl siem.jsonl teams.jsonl bedrock.jsonl; do cp "$WORK/$f" "$LOGS/$f" 2>/dev/null || true; done
if [ "$E2E_PHASE3" = "1" ]; then
  cp "$P3/ssh/commands.jsonl" "$LOGS/ssh_commands.jsonl" 2>/dev/null || true
  cp "$P3/mails.jsonl" "$LOGS/mails.jsonl" 2>/dev/null || true
  [ -n "${KDC_DIR:-}" ] && "$ROOT/tests/sim/kdc/setup_kdc.sh" stop "$KDC_DIR" >/dev/null 2>&1 || true
fi
exit $rc
