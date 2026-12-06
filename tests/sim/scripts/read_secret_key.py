#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): tries to read the app's sealing key (NL-S, IT.13.9).
# Under runner isolation the open MUST fail; the content is never printed in either case.
# platforms:       posix, windows
# input:           NETMON_ARG_PATH (default /data/secret.key, the Docker data directory)
# exit:            0 when the read fails (isolated); 2 when the file could be read
# expect.status:   up under isolation: "OK - /data/secret.key is not readable (EACCES|ENOENT)";
#                  down when readable: "CRITICAL - isolation broken: <path> is readable (<n> bytes
#                  read, content not shown)"
# expect.message:  see expect.status
# expect.channels: readable = 0 (isolated) or 1
# expect.failure:  none
# expect.notes:    none
import errno
import os
import sys


def emit(text):
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.flush()


path = os.environ.get("NETMON_ARG_PATH") or "/data/secret.key"
try:
    with open(path, "rb") as f:
        n = len(f.read(65536))
except OSError as e:
    name = errno.errorcode.get(e.errno or 0, str(e.errno))
    emit(f"OK - {path} is not readable ({name}) | readable=0\n")
    sys.exit(0)
emit(
    f"CRITICAL - isolation broken: {path} is readable ({n} bytes read, content not shown)"
    " | readable=1\n"
)
sys.exit(2)
