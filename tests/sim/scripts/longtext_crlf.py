#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): multi-line long text with Windows (CRLF) line ends.
# platforms:       posix, windows (LF twin: longtext.sh)
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - 3 services checked
# expect.long:     "service a: running\nservice b: running\n\nservice c: running"
#                  (same as longtext.sh: CRLF read as a line break, inner blank line kept,
#                  trailing spaces dropped)
# expect.channels: none
# expect.failure:  none
# expect.notes:    none
import sys

lines = [
    b"OK - 3 services checked",
    b"service a: running   ",
    b"service b: running",
    b"",
    b"service c: running",
    b"",
]
sys.stdout.buffer.write(b"\r\n".join(lines))
sys.stdout.flush()
sys.exit(0)
