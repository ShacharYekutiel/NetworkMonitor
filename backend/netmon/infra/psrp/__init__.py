"""[infra-S6] S6b the PSRP collector for Exchange's management cmdlets (architecture § IT.11.6,
IT.11.7). Read-only by construction (NL-4): `catalog.py` is THE allow-list; only `Command`
objects are ever sent, never script text. Only `client.py` and `clixml.py` import psrpcore
(lazily). Collector code: no database."""
