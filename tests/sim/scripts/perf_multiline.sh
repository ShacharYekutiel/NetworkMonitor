#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): perf data on the first line and continued after the long text.
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - multi-line perf
# expect.long:     "long text line 1\nlong text line 2"
# expect.channels: first = 1; second = 2 (min 0); third = 3 s; fourth_label (label "fourth label") = 4 %
# expect.failure:  none
# expect.notes:    none
printf 'OK - multi-line perf | first=1\n'
printf 'long text line 1\n'
printf 'long text line 2 | second=2;;;0;\n'
printf 'third=3s\n'
printf "'fourth label'=4%%\n"
exit 0
