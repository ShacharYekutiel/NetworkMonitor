#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): Nagios CRITICAL with performance data.
# platforms:       posix (Windows twin: nagios_crit.py)
# input:           none
# exit:            2
# expect.status:   down
# expect.message:  CRITICAL - disk / 98% used
# expect.channels: used = 98 % (warn 80, crit 90 -> defaults warning 0..80, down 0..90;
#                  min 0, max 100)
# expect.failure:  none
# expect.notes:    none
printf 'CRITICAL - disk / 98%% used | used=98%%;80;90;0;100\n'
exit 2
