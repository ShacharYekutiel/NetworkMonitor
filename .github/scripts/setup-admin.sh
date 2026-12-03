#!/usr/bin/env bash
# [1.8.1] CI: create the first administrator through the API the way an operator does, with
# the one-time setup token protection ON (netmon.services.setup_token, docs/api.md "[1.8.1]").
#
#   setup-admin.sh [--cacert FILE] BASE_URL COOKIE_JAR -- READ_TOKEN_CMD...
#
# READ_TOKEN_CMD prints the token file of the running server, e.g.
#   docker compose -p x -f deploy/docker-compose.yml exec -T netmon cat /data/setup-token
#
# Steps (each one asserted):
#   1. GET /api/setup/status: setup_required is true.
#   2. When setup_token_required: read the token with READ_TOKEN_CMD (masked in the job log),
#      POST /api/setup without a token and with a wrong one -> 403 setup_token_invalid.
#      (A server older than 1.8.1 reports no setup_token_required: setup without a token.)
#   3. POST /api/setup with the token -> 201, session cookie in COOKIE_JAR.
#   4. GET /api/setup/status: setup_required is false.
#   5. The token file is gone (READ_TOKEN_CMD fails) and a second POST /api/setup, even with
#      the old token, is refused (409 setup_already_done).
# The token is never printed: it is registered with ::add-mask:: before anything else and goes
# to curl on stdin, not on the command line.
set -euo pipefail

CURL=(curl -sS --max-time 30)
if [ "${1:-}" = --cacert ]; then
  CURL+=(--cacert "${2:?--cacert needs a file}")
  shift 2
fi
BASE="${1:?base URL}"
JAR="${2:?cookie jar}"
shift 2
[ "${1:-}" = -- ] || { echo "usage: $0 [--cacert FILE] BASE_URL COOKIE_JAR -- READ_TOKEN_CMD..." >&2; exit 2; }
shift
[ $# -gt 0 ] || { echo "READ_TOKEN_CMD missing" >&2; exit 2; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() { echo "::error::setup-admin: $*" >&2; exit 1; }

# body USERNAME [TOKEN]: the setup request (JSON) on stdout; the token comes from the env.
body() {
  SETUP_TOKEN_VALUE="${2-}" python3 -c '
import json, os, sys
b = {"username": sys.argv[1], "password": "ci-Secret-123", "email": None, "language": "en"}
t = os.environ.get("SETUP_TOKEN_VALUE")
if t:
    b["setup_token"] = t
print(json.dumps(b))' "$1"
}

# post_setup JAR OUT_FILE USERNAME [TOKEN] -> HTTP status on stdout. Only the real setup
# writes COOKIE_JAR: curl -c rewrites the jar even when the answer sets no cookie.
post_setup() {
  body "$3" "${4-}" | "${CURL[@]}" -o "$2" -w '%{http_code}' -c "$1" -X POST \
    -H 'Content-Type: application/json' --data-binary @- "$BASE/api/setup"
}

# expect GOT WANT ERROR_CODE WHAT: the answer in $tmp/r.json must be WANT with ERROR_CODE
expect() {
  if [ "$1" != "$2" ] || ! grep -q "\"$3\"" "$tmp/r.json"; then
    cat "$tmp/r.json" >&2; echo >&2
    fail "$4 answered $1 (want $2 $3)"
  fi
  echo "$4: $2 $3"
}

status_json() {
  "${CURL[@]}" -f "$BASE/api/setup/status" -o "$tmp/status.json"
  cat "$tmp/status.json"; echo
}

# 1. fresh installation
status_json
python3 - "$tmp/status.json" <<'EOF' || fail "setup_required is not true before the setup"
import json, sys
s = json.load(open(sys.argv[1]))
assert s["setup_required"] is True, s
EOF
required="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("setup_token_required", "absent"))' "$tmp/status.json")"
echo "setup_token_required: $required"

token=""
if [ "$required" = True ]; then
  # 2. the token from the file the server wrote (owner-only) in its data directory
  # (written at startup, right after /api/health turns ok: allow a few seconds)
  for _ in $(seq 30); do
    if token="$("$@" 2>/dev/null | tr -d '\r\n')" && [ -n "$token" ]; then break; fi
    token=""
    sleep 1
  done
  [ -n "$token" ] || fail "cannot read the setup token file (missing or empty after 30 s)"
  echo "::add-mask::$token"
  echo "setup token read from the server's data directory (${#token} characters, masked)"
  code="$(post_setup "$tmp/jar" "$tmp/r.json" admin)"
  expect "$code" 403 setup_token_invalid "setup without a token"
  code="$(post_setup "$tmp/jar" "$tmp/r.json" admin wrong-setup-token-ci)"
  expect "$code" 403 setup_token_invalid "setup with a wrong token"
elif [ "$required" != absent ]; then
  echo "setup token protection reported off by this server (setup_token_required=$required)"
fi

# 3. the real setup
code="$(post_setup "$JAR" "$tmp/r.json" admin "$token")"
[ "$code" = 201 ] || { cat "$tmp/r.json" >&2; fail "setup answered $code (want 201)"; }
echo "first administrator created (201)"

# 4. closed
status_json
grep -q '"setup_required":false' "$tmp/status.json" || fail "setup_required is still true after the setup"

# 5. the token is gone and the setup stays closed
if "$@" >/dev/null 2>&1; then
  fail "the setup token file still exists after the setup"
fi
echo "setup token file deleted"
code="$(post_setup "$tmp/jar" "$tmp/r.json" admin2 "$token")"
expect "$code" 409 setup_already_done "second setup (old token)"
