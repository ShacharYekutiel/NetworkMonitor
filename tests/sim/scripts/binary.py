#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): unparseable binary output (NUL bytes and invalid UTF-8).
# platforms:       posix, windows
# input:           none
# exit:            0
# expect.status:   unknown (the failure status)
# expect.message:  Unparseable output (binary output): <the first 200 characters, control
#                  characters removed, invalid bytes as U+FFFD>
# expect.channels: none
# expect.failure:  unparseable (detail binary)
# expect.notes:    not_utf8 <count of replaced bytes>
import sys

sys.stdout.buffer.write(b"\x7fELF\x02\x01\x01\x00" + bytes(range(256)) * 4)
sys.stdout.flush()
sys.exit(0)
