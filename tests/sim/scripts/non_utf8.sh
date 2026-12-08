#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): non-UTF-8 output (one Latin-1 byte 0xE9).
# platforms:       posix (Windows twin: non_utf8.py)
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - caf� au lait (latin-1)  (the byte is replaced by U+FFFD)
# expect.channels: temp = 21.5, no unit
# expect.failure:  none (one bad byte is not "binary output")
# expect.notes:    not_utf8 1
printf 'OK - caf\351 au lait (latin-1) | temp=21.5\n'
exit 0
