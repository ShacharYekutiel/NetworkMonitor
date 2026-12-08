#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): unparseable output -- a JSON document with an invalid status.
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   unknown (the failure status, custom_scripts_failure_status / on_failure)
# expect.message:  Unparseable output ("status" must be one of up, warning, down, unknown): {"status": "great", ...
#                  (format auto and json alike; the excerpt is the first 200 characters, masked)
# expect.channels: none
# expect.failure:  unparseable (detail status_invalid)
# expect.notes:    none
printf '%s\n' '{"status": "great", "message": "the status is not one of the four"}'
exit 0
