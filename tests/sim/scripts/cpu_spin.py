#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): DANGEROUS (runner limits, S8-02/03; used by S8-Q3).
# Spins on one CPU. Bounded with no limit applied: it stops after 2 s (wall clock) or
# 10^9 iterations, whichever comes first.
# Under RLIMIT_CPU (custom_scripts_cpu_seconds) below 2 s the kernel sends SIGXCPU (24 on Linux)
# at the soft limit (SIGKILL, 9, at the hard limit) and the run ends by that signal; on Windows the
# Job Object CPU limit ends it.
# platforms:       posix, windows
# input:           none
# exit:            0 without limits; killed by SIGXCPU (or SIGKILL) under the CPU limit
# expect.status:   up without limits: "OK - spun <s> s (<n> iterations)";
#                  unknown under the limit: "Stopped by signal 24" (failure signal;
#                  the runtime names custom_scripts_cpu_seconds)
# expect.message:  see expect.status
# expect.channels: cpu = <process CPU seconds> s (only without limits)
# expect.failure:  none without limits; signal under the limit
# expect.notes:    none
import sys
import time

MAX_ITERATIONS = 10**9
start = time.monotonic()
deadline = start + 2.0
n = 0
while n < MAX_ITERATIONS:
    n += 1
    if n % 100000 == 0 and time.monotonic() >= deadline:
        break
wall = time.monotonic() - start
cpu = time.process_time()
sys.stdout.buffer.write(b"OK - spun %.1f s (%d iterations) | cpu=%.3fs\n" % (wall, n, cpu))
sys.stdout.flush()
sys.exit(0)
