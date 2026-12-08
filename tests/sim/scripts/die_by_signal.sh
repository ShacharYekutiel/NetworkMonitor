#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): prints a line, then dies by signal SIGUSR1 (10 on Linux; no core).
# platforms:       posix (twin: die_by_signal.py)
# input:           none
# exit:            none: killed by SIGUSR1
# expect.status:   unknown (the failure status)
# expect.message:  Stopped by signal 10: OK - about to die
# expect.channels: none
# expect.failure:  signal
# expect.notes:    none
printf 'OK - about to die\n'
kill -USR1 $$
exit 0
