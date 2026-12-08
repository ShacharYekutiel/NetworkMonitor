"""[infra-S2] S2-Q0 — the ONTAP mock's account profiles (profile → account name).

No password lives in the repository: ``server.py`` reads the run's password from stdin
(``--password-stdin``); the pytest fixture generates a fresh one per run (``secrets.token_urlsafe``)
and hands it to the tests as ``OntapMock.password``.
"""

PROFILES: dict[str, str] = {
    "ro": "qa-ro",
    "custom_ro": "qa-custom-ro",
    "admin": "qa-admin",
    "custom_rw": "qa-custom-rw",
    "svm_ro": "qa-svm-ro",
    "no_role_read": "qa-no-role-read",
}
