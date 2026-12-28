#!/usr/bin/env bash
# MIT KDC for the phase-3 Kerberos SSO tests (docs/architecture.md §13.11). Linux only, no root.
#
#   tests/sim/kdc/setup_kdc.sh start DIR [PORT]   create realm EXAMPLE.TEST in DIR, start krb5kdc on 127.0.0.1:PORT
#                                                 (default: a free port), export DIR/http.keytab, print env lines
#   tests/sim/kdc/setup_kdc.sh stop DIR
#   tests/sim/kdc/setup_kdc.sh kinit DIR USER [CCACHE]   get a TGT for USER (password from DIR/passwords)
#   tests/sim/kdc/setup_kdc.sh env DIR
#   tests/sim/kdc/setup_kdc.sh winrm DIR [USER...] < password   [infra-S3] S3-Q0, additive: the WinRM principal set
#       (after `start`): service HTTP/winrm.example.test (keytab DIR/winrm.keytab, aes256 + aes128) and the users
#       (default svc-read) with the password read from stdin (one line, generated per run by the caller — never
#       stored in the repository, never printed); a client keytab per user DIR/<user>.keytab (-norandkey: the
#       password keeps working). Run again to set a new password. Prints the extra env lines.
#
#   tests/sim/kdc/setup_kdc.sh psrp DIR [USER...] < password   [infra-S6] S6-Q5, additive: the Exchange PSRP set
#       (after `start`): services HTTP/<fqdn> of the organisation's servers (tests/sim/psrp/org.py; keytab
#       DIR/psrp.keytab, aes256 + aes128), HTTP/host-1..8.example.invalid (a served capture's placeholders) and the
#       users (default svc-exch) with the password from stdin, as `winrm`. psrp.keytab holds exactly those SPNs: a
#       Kerberos device is entered by its FQDN and the product asks for HTTP/<host as entered> (qualify_shortname =
#       ""), so a device at `localhost` or a short name finds no key here, as on a real domain. A caller that needs
#       more names lists them in $KDC_PSRP_EXTRA_SPNS (space-separated; created when missing, never re-keyed).
# Principals: HTTP/localhost, HTTP/127.0.0.1, HTTP/netmon.test (service; keytab DIR/http.keytab, aes256 + aes128),
# users jdoe, asmith, nogroup, olduser (the 2b-3 fake-AD fixture names; password "Kerb-pass-1"), and a second
# keytab DIR/rc4.keytab (rc4-hmac only, for the rc4_only warning). Wrong-realm test: configure
# kerberos.realms without EXAMPLE.TEST and sign in as jdoe@EXAMPLE.TEST (-> sso_failed, audit sso_realm). Packages: apt krb5-kdc krb5-admin-server krb5-user.
# Exits 3 when krb5kdc / kdb5_util are missing (callers skip their tests).
set -euo pipefail
REALM=EXAMPLE.TEST
PASS=Kerb-pass-1
cmd=${1:?start|stop|kinit|env}; DIR=${2:?DIR}
mkdir -p "$DIR"; DIR="$(cd "$DIR" && pwd)"
export KRB5_CONFIG="$DIR/krb5.conf" KRB5_KDC_PROFILE="$DIR/kdc.conf"

need() { command -v "$1" >/dev/null 2>&1 || [ -x "/usr/sbin/$1" ] || { echo "setup_kdc: $1 missing (apt install krb5-kdc krb5-admin-server krb5-user)" >&2; exit 3; }; }
bin() { command -v "$1" 2>/dev/null || echo "/usr/sbin/$1"; }

print_env() {
  echo "export KRB5_CONFIG=$DIR/krb5.conf"
  echo "export KDC_DIR=$DIR"
  echo "export KDC_PORT=$(cat "$DIR/port")"
  echo "export KDC_REALM=$REALM"
  echo "export KDC_KEYTAB=$DIR/http.keytab"
}

case "$cmd" in
start)
  need krb5kdc; need kdb5_util; need kadmin.local
  # A port given by the caller is used as is (a restart keeps it). Otherwise a port BELOW the
  # ephemeral range, free for TCP AND UDP right now (krb5kdc listens on both; a TCP-only bind(0)
  # pick was free for TCP while its UDP twin could be taken: "Address already in use ... Failed
  # setting up a UDP socket"), and on a bind failure up to 3 tries with a new port.
  pick_port() {
    python3 - <<'PY'
import random, socket
for _ in range(500):
    p = random.randrange(20000, 32000)
    socks = []
    try:
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            s = socket.socket(socket.AF_INET, kind)
            socks.append(s)
            s.bind(("127.0.0.1", p))
    except OSError:
        continue
    finally:
        for s in socks:
            s.close()
    print(p)
    break
else:
    raise SystemExit("setup_kdc: no free TCP+UDP port")
PY
  }
  write_conf() {
  PORT=$1
  echo "$PORT" >"$DIR/port"
  cat >"$DIR/krb5.conf" <<CONF
[libdefaults]
  default_realm = $REALM
  dns_lookup_kdc = false
  dns_lookup_realm = false
  dns_canonicalize_hostname = false
  rdns = false
  # krb5 >= 1.18 qualifies short names (localhost) with the DNS search domain; a CI
  # runner's search domain then maps the host to a foreign realm
  qualify_shortname = ""
  udp_preference_limit = 1
  allow_weak_crypto = true
  default_ccache_name = FILE:$DIR/ccache_default
[realms]
  $REALM = {
    kdc = 127.0.0.1:$PORT
    admin_server = 127.0.0.1:$PORT
  }
[domain_realm]
  localhost = $REALM
  127.0.0.1 = $REALM
  netmon.test = $REALM
  # [infra-S3] the WinRM service names (winrm.example.test)
  example.test = $REALM
  .example.test = $REALM
  # [infra-S6] the placeholder hosts of a served capture
  .example.invalid = $REALM
CONF
  cat >"$DIR/kdc.conf" <<CONF
[kdcdefaults]
  kdc_listen = 127.0.0.1:$PORT
  kdc_tcp_listen = 127.0.0.1:$PORT
[realms]
  $REALM = {
    database_name = $DIR/principal
    acl_file = $DIR/kadm5.acl
    key_stash_file = $DIR/stash
    max_life = 10h 0m 0s
    max_renewable_life = 7d 0h 0m 0s
    supported_enctypes = aes256-cts-hmac-sha1-96:normal aes128-cts-hmac-sha1-96:normal rc4-hmac:normal
  }
[logging]
  kdc = FILE:$DIR/kdc.log
CONF
  }
  write_conf "${3:-$(pick_port)}"
  : >"$DIR/kadm5.acl"
  if [ ! -f "$DIR/principal" ]; then
    "$(bin kdb5_util)" create -r "$REALM" -s -P "master-$PASS" >/dev/null
    k() { "$(bin kadmin.local)" -r "$REALM" -q "$1" >/dev/null 2>&1; }
    for u in jdoe asmith nogroup olduser; do k "addprinc -pw $PASS $u"; done
    for s in HTTP/localhost HTTP/127.0.0.1 HTTP/netmon.test; do k "addprinc -randkey $s"; done
    k "ktadd -k $DIR/http.keytab -e aes256-cts-hmac-sha1-96:normal,aes128-cts-hmac-sha1-96:normal HTTP/localhost HTTP/127.0.0.1 HTTP/netmon.test"
    k "addprinc -randkey -e rc4-hmac:normal HTTP/rc4.test"
    k "ktadd -k $DIR/rc4.keytab -e rc4-hmac:normal HTTP/rc4.test"
    printf 'jdoe %s\nasmith %s\nnogroup %s\nolduser %s\n' "$PASS" "$PASS" "$PASS" "$PASS" >"$DIR/passwords"
  fi
  tries=1; [ -n "${3:-}" ] || tries=3
  for try in $(seq 1 "$tries"); do
    mark=0; [ -f "$DIR/kdc.log" ] && mark=$(wc -c <"$DIR/kdc.log")
    if [ -f "$DIR/kdc.pid" ] && kill -0 "$(cat "$DIR/kdc.pid")" 2>/dev/null; then :; else
      "$(bin krb5kdc)" -n -r "$REALM" -P "$DIR/kdc.pid" >>"$DIR/kdc.log" 2>&1 &
      echo $! >"$DIR/kdc.pid"
    fi
    for _ in $(seq 1 50); do
      if echo "$PASS" | kinit -c "FILE:$DIR/ccache_probe" jdoe >/dev/null 2>&1; then
        rm -f "$DIR/ccache_probe"; print_env; exit 0
      fi
      kill -0 "$(cat "$DIR/kdc.pid")" 2>/dev/null || break  # the KDC exited: no use waiting
      sleep 0.2
    done
    # a KDC that exited because its port was taken between the pick and the bind: a new port
    if [ "$try" -lt "$tries" ] && ! kill -0 "$(cat "$DIR/kdc.pid")" 2>/dev/null \
        && tail -c +"$((mark + 1))" "$DIR/kdc.log" | grep -q "Address already in use"; then
      echo "setup_kdc: port $PORT was taken, trying another" >&2
      rm -f "$DIR/kdc.pid"; write_conf "$(pick_port)"; continue
    fi
    break
  done
  echo "setup_kdc: KDC did not answer; log:" >&2; tail -n 20 "$DIR/kdc.log" >&2; exit 1 ;;
stop)
  [ -f "$DIR/kdc.pid" ] && kill "$(cat "$DIR/kdc.pid")" 2>/dev/null || true
  rm -f "$DIR/kdc.pid" ;;
kinit)
  USER=${3:?user}; CC=${4:-FILE:$DIR/ccache_$USER}
  echo "$PASS" | kinit -c "$CC" "$USER" >/dev/null
  echo "export KRB5CCNAME=$CC" ;;
env) print_env ;;
winrm)
  need kadmin.local
  [ -f "$DIR/principal" ] || { echo "setup_kdc: run start first" >&2; exit 2; }
  shift 2
  USERS=("$@"); [ ${#USERS[@]} -gt 0 ] || USERS=(svc-read)
  IFS= read -r WPASS || true
  [ ${#WPASS} -ge 12 ] || { echo "setup_kdc: winrm needs a password of at least 12 characters on stdin" >&2; exit 2; }
  # the password reaches kadmin.local on stdin (`addprinc` / `cpw` without -pw prompt twice), never on a command line
  kq() { "$(bin kadmin.local)" -r "$REALM" -q "$1" >/dev/null 2>&1; }
  kpw() { printf '%s\n%s\n' "$WPASS" "$WPASS" | "$(bin kadmin.local)" -r "$REALM" -q "$1" >/dev/null 2>&1; }
  # kadmin.local exits 0 also when a request failed: existence is read from its output
  exists() { "$(bin kadmin.local)" -r "$REALM" -q "getprinc $1" 2>/dev/null | grep -q '^Principal:'; }
  SPN=HTTP/winrm.example.test
  exists "$SPN" || kq "addprinc -randkey $SPN"
  rm -f "$DIR/winrm.keytab"
  kq "ktadd -k $DIR/winrm.keytab -e aes256-cts-hmac-sha1-96:normal,aes128-cts-hmac-sha1-96:normal $SPN"
  for u in "${USERS[@]}"; do
    if exists "$u"; then kpw "cpw $u"; else kpw "addprinc $u"; fi
    rm -f "$DIR/$u.keytab"
    kq "ktadd -norandkey -k $DIR/$u.keytab $u"  # -norandkey takes the stored keys (no -e list)
  done
  for k in winrm "${USERS[@]}"; do
    [ -s "$DIR/$k.keytab" ] || { echo "setup_kdc: keytab $k.keytab not written" >&2; exit 1; }
    chmod 600 "$DIR/$k.keytab"
  done
  printf '%s\n' "$WPASS" | kinit -c "FILE:$DIR/ccache_winrm_probe" "${USERS[0]}" >/dev/null 2>&1 \
    || { echo "setup_kdc: winrm user ${USERS[0]} cannot get a ticket" >&2; exit 1; }
  kvno -c "FILE:$DIR/ccache_winrm_probe" "$SPN" >/dev/null 2>&1 \
    || { echo "setup_kdc: no service ticket for $SPN" >&2; exit 1; }
  rm -f "$DIR/ccache_winrm_probe"
  echo "export KDC_WINRM_SPN=$SPN"
  echo "export KDC_WINRM_KEYTAB=$DIR/winrm.keytab"
  echo "export KDC_WINRM_USERS=${USERS[*]}" ;;
psrp)
  need kadmin.local
  [ -f "$DIR/principal" ] || { echo "setup_kdc: run start first" >&2; exit 2; }
  shift 2
  USERS=("$@"); [ ${#USERS[@]} -gt 0 ] || USERS=(svc-exch)
  IFS= read -r WPASS || true
  [ ${#WPASS} -ge 12 ] || { echo "setup_kdc: psrp needs a password of at least 12 characters on stdin" >&2; exit 2; }
  kq() { "$(bin kadmin.local)" -r "$REALM" -q "$1" >/dev/null 2>&1; }
  kpw() { printf '%s\n%s\n' "$WPASS" "$WPASS" | "$(bin kadmin.local)" -r "$REALM" -q "$1" >/dev/null 2>&1; }
  exists() { "$(bin kadmin.local)" -r "$REALM" -q "getprinc $1" 2>/dev/null | grep -q '^Principal:'; }
  SPNS=()
  for h in qa-exse-01 qa-exse-02 qa-ex19-01 qa-ex19-02 qa-ex16-01; do SPNS+=("HTTP/$h.example.test"); done
  # [infra-S6] S6-Q4 the placeholder names of a capture served back (HOST-n → host-n.example.invalid)
  for n in 1 2 3 4 5 6 7 8; do SPNS+=("HTTP/host-$n.example.invalid"); done
  for s in "${SPNS[@]}"; do exists "$s" || kq "addprinc -randkey $s"; done
  rm -f "$DIR/psrp.keytab"
  kq "ktadd -k $DIR/psrp.keytab -e aes256-cts-hmac-sha1-96:normal,aes128-cts-hmac-sha1-96:normal ${SPNS[*]}"
  # extra service names a caller asks for: their existing keys, never re-keyed
  read -r -a EXTRA <<<"${KDC_PSRP_EXTRA_SPNS:-}"
  for s in "${EXTRA[@]}"; do
    exists "$s" || kq "addprinc -randkey -e aes256-cts-hmac-sha1-96:normal,aes128-cts-hmac-sha1-96:normal $s"
    kq "ktadd -norandkey -k $DIR/psrp.keytab $s"
    exists "$s" || { echo "setup_kdc: principal $s not created" >&2; exit 1; }
  done
  for u in "${USERS[@]}"; do
    if exists "$u"; then kpw "cpw $u"; else kpw "addprinc $u"; fi
  done
  [ -s "$DIR/psrp.keytab" ] || { echo "setup_kdc: keytab psrp.keytab not written" >&2; exit 1; }
  chmod 600 "$DIR/psrp.keytab"
  printf '%s\n' "$WPASS" | kinit -c "FILE:$DIR/ccache_psrp_probe" "${USERS[0]}" >/dev/null 2>&1 \
    || { echo "setup_kdc: psrp user ${USERS[0]} cannot get a ticket" >&2; exit 1; }
  kvno -c "FILE:$DIR/ccache_psrp_probe" "${SPNS[0]}" >/dev/null 2>&1 \
    || { echo "setup_kdc: no service ticket for ${SPNS[0]}" >&2; exit 1; }
  for s in "${EXTRA[@]}"; do
    kvno -c "FILE:$DIR/ccache_psrp_probe" -k "$DIR/psrp.keytab" "$s" >/dev/null 2>&1 \
      || { echo "setup_kdc: no service ticket for $s, or psrp.keytab does not decrypt it" >&2; exit 1; }
  done
  rm -f "$DIR/ccache_psrp_probe"
  echo "export KDC_PSRP_SPNS=\"${SPNS[*]} ${EXTRA[*]}\""
  echo "export KDC_PSRP_KEYTAB=$DIR/psrp.keytab"
  echo "export KDC_PSRP_USERS=\"${USERS[*]}\"" ;;
*) echo "usage: $0 start|stop|kinit|env|winrm|psrp DIR" >&2; exit 2 ;;
esac
