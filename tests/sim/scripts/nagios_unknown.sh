#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): Nagios UNKNOWN, no performance data.
# platforms:       posix (Windows twin: nagios_unknown.py)
# input:           none
# exit:            3
# expect.status:   unknown (the script's own status, not a failure)
# expect.message:  UNKNOWN - cannot reach the target
# expect.channels: none
# expect.failure:  none
# expect.notes:    none
printf 'UNKNOWN - cannot reach the target\n'
exit 3
