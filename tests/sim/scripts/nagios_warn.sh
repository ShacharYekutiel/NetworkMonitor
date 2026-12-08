#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): Nagios WARNING with performance data.
# platforms:       posix (Windows twin: nagios_warn.py)
# input:           none
# exit:            1
# expect.status:   warning
# expect.message:  WARNING - load average 4.20
# expect.channels: load1 = 4.2 (warn 4, crit 8 -> defaults warning 0..4, down 0..8; min 0);
#                  load5 = 3.1 (same thresholds)
# expect.failure:  none
# expect.notes:    none
printf 'WARNING - load average 4.20 | load1=4.2;4;8;0; load5=3.1;4;8;0;\n'
exit 1
