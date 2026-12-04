#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): Nagios UNKNOWN, no performance data.
# platforms:       posix, windows (POSIX twin: nagios_unknown.sh)
# input:           none
# exit:            3
# expect.status:   unknown (the script's own status, not a failure)
# expect.message:  UNKNOWN - cannot reach the target
# expect.channels: none
# expect.failure:  none
# expect.notes:    none
import sys

sys.stdout.buffer.write(b"UNKNOWN - cannot reach the target\n")
sys.stdout.flush()
sys.exit(3)
