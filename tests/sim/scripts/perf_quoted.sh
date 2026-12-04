#!/bin/sh
# NetworkMonitor script fixture (S8-Q0): quoted perf labels (spaces, '' = a quote, non-ASCII).
# platforms:       posix
# input:           none
# exit:            0
# expect.status:   up
# expect.message:  OK - quoted labels
# expect.channels: free_space   (label "Free Space /")   = 42 GB (min 0, max 100);
#                  it_s_ok      (label "it's ok")        = 1, no unit;
#                  speicher_groe (label "Speicher Größe") = 5 MB (ß has no ASCII fold and is dropped);
#                  c_<8 hex>    (label "זיכרון", no ASCII letter: SHA-256 prefix) = 7 MB;
#                  plain_label  = 2, no unit
# expect.failure:  none
# expect.notes:    none
printf '%s\n' "OK - quoted labels | 'Free Space /'=42GB;;;0;100 'it''s ok'=1 'Speicher Größe'=5MB 'זיכרון'=7MB plain_label=2"
exit 0
