"""[infra-S3] Windows servers over WinRM (architecture § IT.8): collector code, no database.

`wsman.py` (the read-only WS-Man client), `session.py` (`WinrmSession`), `wql.py` (WQL from
typed fields), `catalog.py` (the methods an Invoke may call). S3-02 adds `auth.py` /
`kerberos.py`."""
