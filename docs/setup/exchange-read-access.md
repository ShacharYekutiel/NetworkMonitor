# Exchange Server: read-only access for NetworkMonitor

For the Exchange and Active Directory administrator. Hebrew version: `exchange-read-access.he.md`.
Contract: `docs/architecture.md` § IT.11 (S6 / S6b). It builds on the Windows guide `windows-read-access.md` (S3).

NetworkMonitor monitors Exchange **without an agent and read-only**, in two parts:
- **Part A (always):** it reads each Exchange server like any Windows server (WinRM: services, performance counters,
  the Application log, one registry key for the version), reads the Exchange configuration from Active Directory
  (LDAP **search only**), and checks the server's endpoints from outside (SMTP **without sending mail**, certificates,
  OWA / EWS / autodiscover without signing in).
- **Part B (optional, OFF by default):** it runs **seven fixed `Get-*` management cmdlets** (plus `Get-Command` for the
  rights check) on Exchange's own PowerShell endpoint, to read database-copy health. It sends them as commands, never
  as script text, and with an account whose role allows nothing else.

Every step below is done **by you**. NetworkMonitor never creates accounts, roles or settings in Exchange or AD, and
never runs anything on your servers beyond the reads described here.

> Status (2026-12-04): this guide is the S6 draft. Items marked **unverified** are checked at the owner's Exchange SE
> test round (`docs/dev/infra-s6-stop.md`). Only Exchange Server Subscription Edition is in Microsoft support; 2019
> and 2016 work as "best effort".

## 1. The Exchange servers (Part A, WinRM)

Follow `windows-read-access.md` sections 1–5 on every Exchange server, with the same account (for example
`svc-netmon-read`). Nothing else is needed for the server reads:
- the Exchange services, transport-queue, replication and database counters are read through *Performance Monitor
  Users* and `root\cimv2` (counter class names **unverified** per version);
- the version comes from the registry key `HKLM\SOFTWARE\Microsoft\ExchangeServer\v15\Setup` (read through
  `root\default`, as the "pending reboot" values). Whether that key is readable by a non-administrator is
  **unverified**; if it is not, NetworkMonitor takes the version from Active Directory instead;
- the Application log is read through *Event Log Readers* (Exchange event sources **unverified** per version).

Add each Exchange server to NetworkMonitor by its **FQDN** and bind the templates **Windows server** and **Exchange
server**. The bind dialog offers **Exchange endpoints** (section 3) beside it.

## 2. Active Directory read (Part A, LDAP)

NetworkMonitor reads the Exchange objects in the **configuration naming context** (`CN=Microsoft Exchange,CN=Services,
CN=Configuration,…`): the organisation, Exchange servers, DAGs, mailbox databases and their configured copies. It only
ever sends LDAP **search** (plus bind, StartTLS and unbind); it never adds, modifies or deletes.

**Account.** Choose one of:
- **The AD login settings of NetworkMonitor** (if you already use AD sign-in to NetworkMonitor over LDAPS or StartTLS):
  in the LDAP credential choose "use the AD login settings". No new account or password.
- **A dedicated domain user**, for example `svc-netmon-ldap`, with no group memberships beyond *Domain Users*. Any
  authenticated user can normally read the Exchange configuration container; whether your directory hardening removed
  that is **unverified** — the connection test (section 6) shows it.

You can reuse `svc-netmon-read` from the Windows guide; a separate account is cleaner if your policy separates
directory reads from server access.

**Encryption.** Plain LDAP is refused by NetworkMonitor (no switch):
- **LDAPS** (TCP 636, the default), or **StartTLS** on TCP 389.
- The domain controllers' certificates must be trusted: issued by your internal CA (paste the CA certificate into the
  credential if NetworkMonitor does not already trust it), or pin one certificate's SHA-256 fingerprint (the connection
  test offers it).
- The account signs in with its **UPN** (`svc-netmon-ldap@example.com`) and a password, over TLS only.

**Which domain controllers.** List one to four DCs by name, or give the domain name: NetworkMonitor then finds DCs
through DNS (`_ldap._tcp.dc._msdcs.<domain>`), and every address it finds still passes its outbound-address check.

## 3. Endpoint checks (Part A, from outside)

The companion template **Exchange endpoints** checks each Exchange server from the NetworkMonitor server. Nothing is
signed in to, and **no mail is sent**: on SMTP it sends only `EHLO`, `STARTTLS` and `QUIT` (never `MAIL FROM`), so
your SMTP protocol log shows exactly that.

| Check | Port | What is sent |
|---|---|---|
| SMTP (front end) | TCP 25 | banner, `EHLO`, `STARTTLS`, `EHLO`, `QUIT`; certificate read during STARTTLS |
| SMTP submission | TCP 587 | the same |
| HTTPS certificate | TCP 443 | a TLS handshake (subject, issuer, expiry, SAN, fingerprint only) |
| OWA, EWS, autodiscover | TCP 443 | one `GET` each of `/owa/`, `/EWS/Exchange.asmx`, `/autodiscover/autodiscover.xml`, no credentials; 200, 302 or 401 means "alive"; redirects are not followed |

**Certificate issued to the namespace (load balancer).** The HTTPS checks use the server's own name by default, so they
need a certificate that contains the server's FQDN. If, as usual behind a load balancer, the 443 certificate is issued
to the service namespace (for example `mail.example.com` / `autodiscover.example.com`) and not to each server, set
**Service name (HTTPS certificate)** on the *Exchange endpoints* binding to that name (for example `mail.example.com`).
OWA, EWS, autodiscover and the 443 certificate are then checked under that name: it is sent as the TLS server name and
the HTTP `Host`, and the certificate is verified against it. The connection still goes to this server's own address
(the name is never looked up), certificate verification stays on, and no credential is sent with these checks (a
device whose `http_api` credential would sign in cannot use them). Empty = the server's own name. Bindings made
before version 1.9.1 keep working unchanged; the field appears after **Upgrade** on the binding (a preview shows the
change first). Without the name, those checks report "Hostname mismatch" — do not turn certificate verification off.

Firewall: allow these ports **from the NetworkMonitor server's address** to the Exchange servers (most of them are
already open to clients).

## 4. Summary of network access

| From NetworkMonitor to | Port | Part |
|---|---|---|
| each Exchange server | TCP 5986 (WinRM HTTPS) | A (section 1) |
| each Exchange server | TCP 25, 587, 443 | A (section 3) |
| domain controllers | TCP 636 (LDAPS) or TCP 389 (StartTLS) | A (section 2) |
| domain controllers | TCP / UDP 88 (Kerberos), UDP / TCP 53 (DNS) | A (WinRM Kerberos), B |
| each Exchange server | TCP 443 (`https://<server FQDN>/PowerShell/`) | B (section 5) |

## 5. Management cmdlets (Part B, optional)

Part B is **OFF** until an administrator of NetworkMonitor turns on *Settings › Features › Management cmdlets* **and**
the switch on the Exchange organisation card. Without both, NetworkMonitor opens no PowerShell connection at all.

### 5.1 A dedicated account

Create a **new** domain user only for this, for example `svc-netmon-exch`. Do not use the Windows account of
section 1 and do not add it to any Exchange role group other than the one in 5.2.

### 5.2 A custom read-only role with exactly these cmdlets

The account gets **one** custom role group whose custom role contains **only**:

| Cmdlet | What NetworkMonitor reads with it |
|---|---|
| `Get-MailboxDatabaseCopyStatus` | copy status, content index, copy / replay queue |
| `Get-MailboxDatabase` (with `-Status`) | mounted on, size, last backups |
| `Get-DatabaseAvailabilityGroup` (with `-Status`) | DAG members, operational servers, witness |
| `Get-ExchangeServer` | name, version, roles, site |
| `Get-ServerComponentState` | component states (maintenance) |
| `Get-Queue` | transport queues (no message details) |
| `Get-ExchangeCertificate` | certificate metadata only (never the private key) |

`Get-Command` is a standard command of every Exchange remote session (it is not a role entry); NetworkMonitor uses it
only to list what the account can run (5.5). That it is always available is **unverified**.

Do **not** use the built-in *View-Only Organization Management* role group: it also contains *View-Only Recipients*,
which reads every mailbox's properties.

Steps in the **Exchange Management Shell**, as an Exchange organisation administrator (role and group names are
examples):

1. Create a custom role from the built-in **View-Only Configuration** role:
   `New-ManagementRole -Name "NetworkMonitor Read" -Parent "View-Only Configuration"`
2. List its entries: `Get-ManagementRoleEntry "NetworkMonitor Read\*"`.
3. Remove **every** entry that is not one of the seven cmdlets above, for example:
   `Get-ManagementRoleEntry "NetworkMonitor Read\*" | Where-Object { $_.Name -notin @('Get-MailboxDatabaseCopyStatus','Get-MailboxDatabase','Get-DatabaseAvailabilityGroup','Get-ExchangeServer','Get-ServerComponentState','Get-Queue','Get-ExchangeCertificate') } | Remove-ManagementRoleEntry -Confirm:$false`
   Check the result with step 2 again: exactly seven entries.
4. Create a role group with only that role and only that account:
   `New-RoleGroup -Name "NetworkMonitor Read Group" -Roles "NetworkMonitor Read" -Members svc-netmon-exch`

**Unverified:** whether all seven cmdlets are entries of *View-Only Configuration* in your version. A custom role can
only contain entries of its parent. If step 2 lacks one of them, do **not** pick a broader parent: tell the
NetworkMonitor team which cmdlet is missing. NetworkMonitor then shows that cmdlet's data as "not permitted" and works
without it. (Owner item 29: for now these are documented steps; a script that creates the role is not shipped.)

### 5.3 The PowerShell endpoint over HTTPS

NetworkMonitor connects to Exchange's own remote PowerShell endpoint, `https://<server FQDN>/PowerShell/`
(configuration `Microsoft.Exchange`), on a member server of the organisation.
- **HTTPS is required** by default (Settings › Protections › "Exchange cmdlets over HTTPS only"). The `PowerShell`
  virtual directory is commonly reached over HTTP with Kerberos encryption by Exchange's own tools (recollection,
  **unverified** for SE); make sure `https://<server FQDN>/PowerShell/` answers on 443.
- The certificate on 443 must be trusted by NetworkMonitor **and contain the server's FQDN** (NetworkMonitor checks the
  name). If your certificate only names `mail.example.com`, either add the servers' FQDNs to it, or pin the
  certificate's SHA-256 fingerprint in the credential (one pin for all servers, which fits a shared certificate).
- HTTP is possible only if you turn that protection off; NetworkMonitor then still requires Kerberos message
  encryption, and never sends an unencrypted body. We recommend HTTPS.

### 5.4 Kerberos only

- The cmdlet account signs in with **Kerberos only** (no NTLM, no Basic). Enter its UPN and password, or a keytab, in
  NetworkMonitor's "Exchange cmdlets" credential (typed only there).
- The service name is `HTTP/<server FQDN>`; add servers to NetworkMonitor by FQDN.
- Clock within 5 minutes of the domain controllers.
- **KDC:** as in `windows-read-access.md` section 5 — if Kerberos sign-in to NetworkMonitor's web interface (SSO) is on,
  enter one or more domain controllers as the KDC in this credential.

### 5.5 The rights check (excess rights block collection)

Each time the connection is tested, when Part B is turned on, and once a day, NetworkMonitor runs `Get-Command` in the
session and compares the list with the seven cmdlets and the session's standard commands (`Get-Command`,
`Get-FormatData`, `Get-Help`, `Select-Object`, `Measure-Object`, `Out-Default`, `Exit-PSSession` — exact set
**unverified**, recorded at the test round).
- **Anything more** (for example a `Set-*` cmdlet) → the organisation's cmdlet collection **stops** until a
  NetworkMonitor administrator explicitly accepts the risk (Settings › Protections, ON by default). The organisation
  card names the extra cmdlets.
- A missing cmdlet is not "too much": that data shows "not permitted".
- If the list cannot be read, NetworkMonitor shows a warning and continues.

To see the same thing yourself (read-only), in the Exchange Management Shell:
`Get-ManagementRoleAssignment -RoleAssignee svc-netmon-exch | Format-Table Role,RoleAssigneeName`
and
`Get-ManagementRoleEntry "NetworkMonitor Read\*" | Format-Table Name`.
Expected: one assignment (your custom role, through the role group) and the seven names.

## 6. Check in NetworkMonitor

*Settings › Connection profiles › Test*:
- **LDAP credential** (on the organisation device): resolve → connect → tls → bind → read; "read" names the Exchange
  organisation found. Typical failures: `plain_ldap_refused`, `tls` (certificate not trusted), `bind_failed`,
  `no_exchange_org` (the account cannot see the configuration container).
- **Exchange cmdlets credential** (Part B): resolve → connect → tls → auth → runspace → commands; the last step should
  say **"only the approved commands"**. Typical failures: `https_required`, `kdc_required_with_sso`, `clock_skew`,
  `endpoint_not_found`, `runspace_refused`.

## 7. What not to do

- Do not give either account administrator rights, *Organization Management*, or *View-Only Organization Management*.
- Do not open WinRM, LDAP or the PowerShell endpoint to the whole network: only from the NetworkMonitor server.
- Do not paste passwords anywhere except NetworkMonitor's credential forms.
