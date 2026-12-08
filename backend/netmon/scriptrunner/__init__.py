"""[infra-S8] The script runner (architecture § IT.13): a separate process with its own identity
that lists, hashes and runs the custom scripts an OS administrator placed in the scripts
directory. Python standard library only; it never imports the app (database, models, settings,
secrets, services): `tests/test_scriptrunner_import_rules.py`."""
