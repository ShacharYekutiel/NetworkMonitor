#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): sleeps, for the timeout (custom_scripts_timeout_s).
# platforms:       posix, windows (POSIX twin: sleeper.sh)
# input:           NETMON_ARG_SECONDS (default 300)
# exit:            0 when it wakes up
# expect.status:   unknown by default: the runner's timeout ends it (runtime failure, S8-03 / S8-08:
#                  "timed out after 30 s (custom_scripts_timeout_s)"; the parser never sees it);
#                  up with NETMON_ARG_SECONDS below the timeout
# expect.message:  OK - slept <seconds> s
# expect.channels: none
# expect.failure:  timeout (runtime) by default; none when it wakes up
# expect.notes:    none
import os
import sys
import time

s = os.environ.get("NETMON_ARG_SECONDS", "300")
time.sleep(float(s))
sys.stdout.buffer.write(b"OK - slept " + s.encode("ascii", "replace") + b" s\n")
sys.stdout.flush()
sys.exit(0)
