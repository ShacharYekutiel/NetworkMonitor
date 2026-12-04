#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): a valid-looking line but exit code 4 (outside 0-3).
# platforms:       posix (Windows twin: exit4.py)
# input:           none
# exit:            4
# expect.status:   unknown (the failure status)
# expect.message:  Exit code 4: the script contract allows 0–3: OK - looks fine | x=1
# expect.channels: none (a failure stores no value)
# expect.failure:  exit_code
# expect.notes:    none
printf 'OK - looks fine | x=1\n'
exit 4
