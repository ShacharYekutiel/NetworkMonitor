"""[infra-S1] S1-Q0 — the simulator login: TEST-ONLY constants, defined here and nowhere else.

vcsim accepts exactly this pair when started by vcsimctl.py (unless ``--any-login`` or an own
``--username`` / ``--password``). It protects nothing and is not a secret; it is deliberately never
written to ready.json, the env file or stdout — consumers import it from this module.
"""

VCSIM_TEST_ONLY_USERNAME = "netmon-test"
VCSIM_TEST_ONLY_PASSWORD = "vcsim-test-only-password"
