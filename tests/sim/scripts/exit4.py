#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): a valid-looking line but exit code 4 (outside 0-3).
# platforms:       posix, windows (POSIX twin: exit4.sh)
# input:           none
# exit:            4
# expect.status:   unknown (the failure status)
# expect.message:  Exit code 4: the script contract allows 0–3: OK - looks fine | x=1
# expect.channels: none (a failure stores no value)
# expect.failure:  exit_code
# expect.notes:    none
import sys

sys.stdout.buffer.write(b"OK - looks fine | x=1\n")
sys.stdout.flush()
sys.exit(4)
