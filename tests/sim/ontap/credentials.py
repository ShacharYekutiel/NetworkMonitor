"""[infra-S2] S2-Q0 — the ONTAP mock's logins: TEST-ONLY constants, defined here and nowhere else.

Every profile account of the mock (``PROFILES``) accepts exactly this password. It protects nothing and is not a
secret; it is deliberately never written to the READY line, a fixture, the request log or stdout — consumers import
it from this module.
"""

ONTAP_TEST_ONLY_PASSWORD = "ontap-test-only-password"

# profile → account name (tests/sim/ontap/README.md "Account profiles")
PROFILES: dict[str, str] = {
    "ro": "qa-ro",
    "custom_ro": "qa-custom-ro",
    "admin": "qa-admin",
    "custom_rw": "qa-custom-rw",
    "svm_ro": "qa-svm-ro",
    "no_role_read": "qa-no-role-read",
}
