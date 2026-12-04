#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): the JSON contract (detected by format "auto"; also "json").
# platforms:       posix, windows (POSIX twin: json_contract.sh)
# input:           none
# exit:            0 (the status comes from the JSON document)
# expect.status:   warning
# expect.message:  2 queues over the limit
# expect.long:     "queue a: 120\nqueue b: 300"
# expect.channels: queue_a (key "Queue A") = 120 # (unit "c"; warn 100 (a number = the range
#                  "100"), crit "200" -> defaults warning 0..100, down 0..200);
#                  queue_b = 300, no unit (warn "100", crit "~:250" -> defaults warning 0..100,
#                  down max 250);
#                  latency = no value (null), ms
# expect.failure:  none (the extra member "extra" is ignored)
# expect.notes:    none
import json
import sys

doc = {
    "status": "warning",
    "message": "2 queues over the limit\nqueue a: 120\nqueue b: 300",
    "channels": [
        {"key": "Queue A", "value": 120, "unit": "c", "warn": 100, "crit": "200"},
        {"key": "queue_b", "value": 300, "warn": "100", "crit": "~:250"},
        {"key": "latency", "value": None, "unit": "ms"},
    ],
    "extra": "ignored",
}
sys.stdout.buffer.write(json.dumps(doc, indent=2).encode("utf-8") + b"\n")
sys.stdout.flush()
sys.exit(0)
