#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): multi-line long text, no perf data.
# platforms:       posix (Windows twin with CRLF line ends: longtext_crlf.py)
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - 3 services checked
# expect.long:     "service a: running\nservice b: running\n\nservice c: running" (inner blank line kept,
#                  trailing spaces and the trailing blank line dropped)
# expect.channels: none
# expect.failure:  none
# expect.notes:    none
printf 'OK - 3 services checked\n'
printf 'service a: running   \n'
printf 'service b: running\n'
printf '\n'
printf 'service c: running\n'
printf '\n'
exit 0
