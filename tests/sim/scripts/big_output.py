#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): exactly 1 MiB (1 048 576 bytes) of output.
# platforms:       posix, windows
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - 1 MiB of output
# expect.long:     filler lines "line 000001 ..." then "end of output" (no "|" before the last line)
# expect.channels: size = 1048576 B (first line); tail = 1 (perf after "|" on the very last line)
# expect.failure:  none
# expect.notes:    none when parsed whole; the runner cuts stdout at
#                  custom_scripts_stdout_max_bytes (65 536 by default): stdout_truncated + a
#                  note naming the setting (S8-03 / S8-08), and "tail" is then missing
#                  (reported missing, never silently dropped)
import sys

TOTAL = 1024 * 1024
head = b"OK - 1 MiB of output | size=1048576B\n"
tail = b"end of output | tail=1\n"
filler = []
size = len(head) + len(tail)
n = 0
while True:
    n += 1
    line = b"line %06d " % n + b"x" * 64 + b"\n"
    if size + len(line) > TOTAL:
        break
    filler.append(line)
    size += len(line)
pad = TOTAL - size  # the last filler line takes the remainder so the total is exact
if pad:
    filler.append(b"p" * (pad - 1) + b"\n")
out = sys.stdout.buffer
out.write(head)
out.write(b"".join(filler))
out.write(tail)
out.flush()
sys.exit(0)
