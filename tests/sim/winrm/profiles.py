"""[infra-S3] S3-Q0 — the WS-Man simulator's account profiles (architecture § IT.8.10).

No password lives in the repository: ``server.py`` reads the run's password from stdin
(``--password-stdin``); every Basic / NTLM account below accepts it. Kerberos principals come from
``tests/sim/kdc/setup_kdc.sh winrm`` and are mapped to a profile with ``--kerberos-user``
(default ``svc-read=nonadmin``). A client certificate whose CN is ``CERT_PREFIX + <profile>``
(issued by ``server.py`` into the state directory) authenticates as that profile.
"""

DOMAIN = "EXAMPLE"
COMPUTER = "QA-WIN-01"

# profile → (account name, what the profile does)
PROFILES: dict[str, str] = {
    "nonadmin": "qa-nonadmin",  # reads everything; CheckAccess denied; no privileged group
    "local_admin": "qa-local-admin",  # member of Administrators; UAC-filtered: CheckAccess denied
    "domain_admin": "qa-domain-admin",  # CheckAccess granted (Domain Admins, nested in Administrators)
    "no_wmi_acl": "qa-no-wmi-acl",  # 0x80041003 on root/cimv2 and root/default
    "no_rmu": "qa-no-rmu",  # not in Remote Management Users: every request → AccessDenied
    # owner (Server 2025): as nonadmin, but the Service Control Manager refuses the service list
    # (Win32_Service → WS-Man 0x80338104, Windows' real fault shape: the text in Reason and Message)
    "no_scm": "qa-no-scm",
    # as nonadmin, the SCM entry granted, but the third-party services (qa-*) keep their default
    # descriptor: listed without StartMode (architect review: expected, not verified on Windows)
    "no_svc_config": "qa-no-svc-config",
}
CERT_PREFIX = "qa-cert-"
DEFAULT_KERBEROS = {"svc-read": "nonadmin"}
