#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): DANGEROUS (runner limits, S8-02/03; used by S8-Q3).
# A bounded fork bomb: a binary fork tree (every process forks two children) of depth
# NETMON_ARG_DEPTH (default 5 = 63 processes, at most 7 = 255). It stops by itself even with no
# limit applied: no fork after 2 s (wall clock), every process ends by 2 s, and the tree never
# exceeds 2^(depth+1) - 1 processes.
# Under the process limit (custom_scripts_max_processes = 32: a per-run cgroup pids.max, else
# RLIMIT_NPROC; a Job Object on Windows) a fork fails and the run reports it. Note: RLIMIT_NPROC
# does not apply to root; S8-Q3 runs it as the runner UID.
# platforms:       posix only (os.fork)
# input:           NETMON_ARG_DEPTH (default 5, 0..7)
# exit:            0 without limits; 2 when a fork was refused
# expect.status:   up without limits: "OK - fork tree of depth 5 finished (63 processes)";
#                  down under the process limit: "CRITICAL - fork refused (<errno>): the process
#                  limit stopped the tree (<n> processes)"
# expect.message:  see expect.status
# expect.channels: processes = <n started, root included>; refused = <forks refused>
# expect.failure:  none (the script reports the refusal itself)
# expect.notes:    none
import errno
import os
import sys
import time

DEADLINE = time.monotonic() + 2.0
depth_max = min(max(int(os.environ.get("NETMON_ARG_DEPTH") or 5), 0), 7)
first_errno = [0]


def node(depth):
    """Returns (processes in this subtree, forks refused in it); a child encodes it in its exit
    code: bit 7 = a refusal below, bits 0..6 = processes (a child's subtree is at most 127)."""
    procs, refused, kids = 1, 0, []
    if depth < depth_max:
        for _ in range(2):
            if time.monotonic() >= DEADLINE:
                break
            try:
                pid = os.fork()
            except OSError as e:
                refused += 1
                first_errno[0] = first_errno[0] or e.errno or 0
                break
            if pid == 0:
                p, r = node(depth + 1)
                os._exit(min(p, 127) | (128 if r else 0))
            kids.append(pid)
    else:  # a leaf stays alive a little, so the tree exists at the same time
        time.sleep(max(0.0, min(0.5, DEADLINE - time.monotonic())))
    for pid in kids:
        _, status = os.waitpid(pid, 0)
        if os.WIFEXITED(status):
            code = os.WEXITSTATUS(status)
            procs += code & 127
            refused += 1 if code & 128 else 0
        else:
            refused += 1
    return procs, refused


procs, refused = node(0)
perf = f" | processes={procs} refused={refused}"
if refused:
    name = errno.errorcode.get(first_errno[0], "a child")
    sys.stdout.buffer.write(
        b"CRITICAL - fork refused (%s): the process limit stopped the tree (%d processes)%s\n"
        % (name.encode(), procs, perf.encode())
    )
    sys.stdout.flush()
    sys.exit(2)
sys.stdout.buffer.write(
    b"OK - fork tree of depth %d finished (%d processes)%s\n" % (depth_max, procs, perf.encode())
)
sys.stdout.flush()
sys.exit(0)
