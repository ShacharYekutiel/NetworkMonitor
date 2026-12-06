#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): plain text that is not JSON (e.g. an HTML error page).
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up with format auto or nagios (any text is a Nagios message);
#                  unknown with format json (failure unparseable, detail not_json)
# expect.message:  auto: <html><body>502 Bad Gateway</body></html>
#                  json: Unparseable output (not a JSON document): <html><body>502 Bad Gateway</body></html>
# expect.channels: none
# expect.failure:  none (auto); unparseable / not_json (json)
# expect.notes:    none
printf '<html><body>502 Bad Gateway</body></html>\n'
exit 0
