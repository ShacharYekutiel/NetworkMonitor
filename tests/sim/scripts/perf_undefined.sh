#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): "U" = no value (with and without a unit).
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - some values undefined
# expect.channels: rtt = no value, no unit (warn 100, crit 200 -> defaults warning 0..100,
#                  down 0..200; min 0);
#                  jitter = no value, ms; loss = 0 % (warn 20, crit 60 -> defaults warning 0..20,
#                  down 0..60; min 0, max 100)
# expect.failure:  none
# expect.notes:    none ("U" is not counted as a value not understood)
printf 'OK - some values undefined | rtt=U;100;200;0; jitter=Ums loss=0%%;20;60;0;100\n'
exit 0
