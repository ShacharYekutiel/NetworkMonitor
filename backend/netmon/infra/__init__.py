"""[infra-F0] Infrastructure monitoring foundations (architecture.md § IT.3).

Import rule (tests/test_infra_import_rules.py): the collector code — `netmon.infra.kinds.*` and
`netmon.infra.collector.sessions` — never imports the database layer (`netmon.db`,
`netmon.models`, `sqlalchemy`, `asyncpg`) or `netmon.runtime`, so it can later run in a separate
collector process. Keep this package `__init__` free of imports for the same reason."""
