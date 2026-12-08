#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): prints a line, then dies by signal SIGUSR1 (10 on Linux;
# no core).
# platforms:       posix (twin: die_by_signal.sh); Windows has no SIGUSR1 (a Windows crash is
#                  an exit code such as 0xC0000005, covered by exit_code in the parser tests)
# input:           none
# exit:            none: killed by SIGUSR1
# expect.status:   unknown (the failure status)
# expect.message:  Stopped by signal 10: OK - about to die
# expect.channels: none
# expect.failure:  signal
# expect.notes:    none
import os
import signal
import sys

sys.stdout.buffer.write(b"OK - about to die\n")
sys.stdout.flush()
os.kill(os.getpid(), signal.SIGUSR1)
sys.exit(0)
