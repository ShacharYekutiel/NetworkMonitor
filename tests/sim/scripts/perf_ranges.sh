#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): threshold ranges with full Nagios semantics (IT.13.7 table).
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up (the script's status; the defaults below are per channel)
# expect.message:  OK - threshold ranges
# expect.channels: every value is 5;
#                  a: warn "10" / crit "20"      -> warning 0..10, down 0..20 (channel status up);
#                  b: warn "0:10" / crit "~:20"  -> warning 0..10, down max 20 (up);
#                  c: warn "10:" / crit "5:"     -> warning min 10, down min 5 (warning);
#                  d: warn "@10:20" / crit "1:30" -> warn inverted: not applied, text kept;
#                     down 1..30 (up);
#                  e: warn "~:" (never alerts: no default) / crit "x" (unreadable, ignored) (up);
#                  f: warn "-5:10" / crit "5:3"  -> warning -5..10; crit unreadable (start > end) (up)
# expect.failure:  none
# expect.notes:    invalid_limit 2 (crit "x" of e, crit "5:3" of f); inverted_range 1 (warn of d)
printf 'OK - threshold ranges | a=5;10;20 b=5;0:10;~:20 c=5;10:;5: d=5;@10:20;1:30 e=5;~:;x f=5;-5:10;5:3\n'
exit 0
