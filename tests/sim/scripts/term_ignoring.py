#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): DANGEROUS (runner limits, S8-02/03; used by S8-Q3).
# Ignores SIGTERM and starts a grandchild that calls setsid() (leaving the run's process group and
# session) and also ignores SIGTERM; both sleep. The network lead requires that the timeout kills
# the grandchild too (NL-8): a SIGTERM / SIGKILL to the process group alone does NOT reach it.
# Bounded: both processes end by themselves after NETMON_ARG_SECONDS (default 30, at most 300).
# The grandchild keeps the inherited stdout open, so a reader waiting for EOF waits for it too.
# platforms:       posix only (the Windows twin of the grandchild test uses a Job Object)
# input:           NETMON_ARG_SECONDS (lifetime, default 30)
# exit:            0 when the lifetime ends without a kill
# expect.status:   unknown under the runner: the timeout ends the run (runtime failure, S8-03 /
#                  S8-08) and afterwards NEITHER pid exists; up when it outlives nothing
#                  (lifetime < timeout)
# expect.message:  first line, printed and flushed once the grandchild has called setsid():
#                  "OK - child <pid> and setsid grandchild <pid> ignore SIGTERM"
# expect.channels: child_pid = <pid>; grandchild_pid = <pid> (so a test can check both are gone)
# expect.failure:  timeout (runtime) under the runner; none without limits
# expect.notes:    none
import os
import signal
import sys
import time

lifetime = min(max(float(os.environ.get("NETMON_ARG_SECONDS") or 30), 0.0), 300.0)
deadline = time.monotonic() + lifetime
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdout.flush()
ready_r, ready_w = os.pipe()
pid = os.fork()
if pid == 0:  # the grandchild (the runner's child is this script)
    try:
        os.close(ready_r)
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        os.write(ready_w, b"1")  # setsid done: the first line may be printed now
        os.close(ready_w)
        while time.monotonic() < deadline:
            time.sleep(min(0.2, max(deadline - time.monotonic(), 0.0)))
    finally:
        os._exit(0)
os.close(ready_w)
os.read(ready_r, 1)  # the line below is printed only once the grandchild has its own session
os.close(ready_r)
me = os.getpid()
sys.stdout.buffer.write(
    b"OK - child %d and setsid grandchild %d ignore SIGTERM | child_pid=%d grandchild_pid=%d\n"
    % (me, pid, me, pid)
)
sys.stdout.flush()
while time.monotonic() < deadline:
    time.sleep(min(0.2, max(deadline - time.monotonic(), 0.0)))
os.waitpid(pid, 0)
sys.exit(0)
