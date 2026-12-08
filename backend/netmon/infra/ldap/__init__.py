"""[infra-S6] The monitoring LDAP client (architecture § IT.11.1, IT.11.2, IT.11.5).

- `filter.py`: our RFC 4515 filter builder and RFC 4514 DN handling — no filter or DN text is
  ever taken from a template file;
- `connect.py`: egress-checked connections (LDAPS / StartTLS only, `tlspin` semantics, the
  per-address connect loop), a simple bind;
- `search.py`: the paged search and the row conversion;
- `srv.py`: DNS SRV of a domain's domain controllers;
- `session.py`: the collector session of source `ldap`.

**Only `search` is ever sent** (plus bind, StartTLS, unbind): this package has no call of
ldap3's write, compare or extended operations — a static test scans it (NL-4).

Only this package imports `ldap3` for monitoring reads (import rule). Collector code: no
database."""
