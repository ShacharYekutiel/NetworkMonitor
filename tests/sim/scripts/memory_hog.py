#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): DANGEROUS (runner limits, S8-02/03; used by S8-Q3).
# Allocates and touches memory in 16 MiB chunks up to NETMON_ARG_MB (default 768, at most 2048),
# above the default custom_scripts_memory_mb (512). Bounded with no limit applied: it stops at the
# size or after 2 s (wall clock), whichever comes first, then frees everything and exits.
# platforms:       posix, windows
# input:           NETMON_ARG_MB (default 768, 16..2048)
# exit:            0 without limits; 1 when an allocation is refused (MemoryError under
#                  RLIMIT_DATA / a Job Object memory limit); killed by SIGKILL when a cgroup
#                  memory.max is hit (the kernel's OOM kill)
# expect.status:   up without limits: "OK - allocated 768 MB | allocated=768MB";
#                  under the memory limit: unknown, no stdout (parser failure no_output, exit 1;
#                  the runtime reports "stopped: memory limit 512 MB (custom_scripts_memory_mb)")
# expect.message:  see expect.status; stderr "memory refused after <n> MB"
# expect.channels: allocated = <n> MB (only without limits)
# expect.failure:  none without limits; no_output (MemoryError) or signal (cgroup OOM kill) under
#                  the limit
# expect.notes:    none
import os
import sys
import time

CHUNK_MB = 16
deadline = time.monotonic() + 2.0
target = min(max(int(os.environ.get("NETMON_ARG_MB") or 768), CHUNK_MB), 2048)
chunks = []
try:
    while len(chunks) * CHUNK_MB < target and time.monotonic() < deadline:
        chunks.append(bytearray(b"\x01") * (CHUNK_MB * 1024 * 1024))  # written: pages touched
except MemoryError:
    got = len(chunks) * CHUNK_MB
    chunks = []
    sys.stderr.write(f"memory refused after {got} MB\n")
    sys.stderr.flush()
    sys.exit(1)
got = len(chunks) * CHUNK_MB
chunks = []
sys.stdout.buffer.write(b"OK - allocated %d MB | allocated=%dMB\n" % (got, got))
sys.stdout.flush()
sys.exit(0)
