#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): Nagios OK with performance data.
# platforms:       posix, windows (POSIX twin: nagios_ok.sh)
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - 3 of 3 checks passed
# expect.channels: time = 0.012 s (warn 1, crit 2 -> defaults warning 0..1, down 0..2;
#                  min 0, max 10);
#                  checks = 3, no unit (min 0)
# expect.failure:  none
# expect.notes:    none
import sys

sys.stdout.buffer.write(b"OK - 3 of 3 checks passed | time=0.012s;1;2;0;10 checks=3;;;0;\n")
sys.stdout.flush()
sys.exit(0)
