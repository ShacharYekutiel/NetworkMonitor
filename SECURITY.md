# Security policy

## Supported versions

Security fixes are made for the **latest release** of NetworkMonitor only. If you run an older
version, please upgrade to the latest release first and check whether the problem is still there.

## Reporting a vulnerability

Please report security problems **privately**, through GitHub's private vulnerability reporting:

**[Report a vulnerability](https://github.com/ShacharYekutiel/NetworkMonitor/security/advisories/new)**
(the "Security" tab of the repository, then "Report a vulnerability").

Please **do not** open a public issue, discussion or pull request for a security problem, and do
not use the in-app "Report a bug" button for it: issues are public.

### What to include

- The NetworkMonitor version, and how it is installed (Docker image, compose, installer).
- Which part is affected (a screen, an API endpoint, the poller, an integration).
- What an attacker could do, and what they need for it (no account, a viewer, an admin, network
  access to the server, …).
- Steps to reproduce, or a minimal proof of concept.
- Any idea you have for a fix or a workaround.

### What not to include

Even in a private report, keep your own environment out of it: do not send real passwords, API
tokens, private keys, SNMP communities, or your network's addresses and host names. Use
placeholders (`192.0.2.10`, `example.com`, `<token>`) instead; if something real is needed to
reproduce the problem, say so and we will agree on a safe way.

## What happens next

- We will acknowledge the report and may ask follow-up questions in the private advisory.
- We will confirm whether it is a vulnerability, work on a fix, and keep you updated on progress.
- The fix is published in a new release, together with a security advisory. We are happy to credit
  you in it, unless you prefer not to be named.
- Please keep the details private until the fixed release is out.

We cannot promise fixed response times, but security reports take priority over other work.
