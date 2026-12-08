#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): Nagios CRITICAL with performance data.
# platforms:       posix, windows (POSIX twin: nagios_crit.sh)
# input:           none
# exit:            2
# expect.status:   down
# expect.message:  CRITICAL - disk / 98% used
# expect.channels: used = 98 % (warn 80, crit 90 -> defaults warning 0..80, down 0..90;
#                  min 0, max 100)
# expect.failure:  none
# expect.notes:    none
import sys

sys.stdout.buffer.write(b"CRITICAL - disk / 98% used | used=98%;80;90;0;100\n")
sys.stdout.flush()
sys.exit(2)
