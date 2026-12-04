#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): every unit of the Nagios plugin guidelines, plus an unknown one.
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - every unit
# expect.channels: t_s = 1.5 s; t_ms = 12 ms; t_us = 7 us; pct = 50 %; bytes = 10 B; kb = 1 KB;
#                  kb_lower = 1 KB (written "kb"); mb = 2 MB; gb = 3 GB; tb = 4 TB;
#                  count = 99 # (counter "c" stored as is, unit "#"); plain = 5, no unit;
#                  odd = 3 "furlongs" (unit kept as written, unit_known false) -- 13 channels, all known but odd
# expect.failure:  none
# expect.notes:    none
printf 'OK - every unit | t_s=1.5s t_ms=12ms t_us=7us pct=50%% bytes=10B kb=1KB kb_lower=1kb mb=2MB gb=3GB tb=4TB count=99c plain=5 odd=3furlongs\n'
exit 0
