#!/usr/bin/env bash
# [infra-S1] S1-Q0 — start / stop vcsim (+ privilege shim) for tests. Thin wrapper; see vcsimctl.py and README.md.
#   run.sh [run|start] [--version 7.0.3|8.0.3|9.1.0|9.2.0|default] [--esx] [--shim PROFILE] [--about VERSION]
#          [--state-dir DIR] [--port N] [--host ADDR] [--any-login | --password-stdin [--username U]] [-- <extra vcsim flags, e.g. -vm 800 -host 20>]
#   run.sh stop --state-dir DIR
# Prints "READY {json}" on stdout when the simulator answers; `run` (default) stays in the foreground until
# SIGTERM / SIGINT. Python: $PYTHON, else python3 (stdlib only); openssl CLI for the test CA.
set -euo pipefail
exec "${PYTHON:-python3}" "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/vcsimctl.py" "$@"
