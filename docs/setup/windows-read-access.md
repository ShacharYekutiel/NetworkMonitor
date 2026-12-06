# Windows servers: read-only access for NetworkMonitor (WinRM)

For the administrator of the Windows servers to be monitored. Hebrew version: `windows-read-access.he.md`.
Contract: `docs/architecture.md` § IT.8 (S3) and § IT.9 (S4, failover clusters).

NetworkMonitor reads Windows servers **without an agent** over WinRM (WS-Management, HTTPS port 5986). It sends only
read operations — enumerate WMI classes and read a few fixed registry values. It never runs commands or PowerShell, and
never changes anything on the server. Every step below is done **by you**, the server administrator. NetworkMonitor
does not run anything on your servers. This guide and the check script only describe and verify the access; they
grant nothing by themselves.

> Status (2026-12-04): this guide is the S3 draft. The steps are checked against Microsoft documentation, but not yet
> on a lab server. The check script (section 7) has not been run on Windows yet; the owner's S3 test round runs it
> first.

## 1. One dedicated domain account, without administrator rights

- Create a domain user only for monitoring, for example `svc-netmon-read`.
- Do **not** add it to `Administrators`, `Domain Admins`, `Server Operators`, `Backup Operators`, `Account Operators`,
  `Print Operators` or `Hyper-V Administrators`.
- If the account can change a server (for example, it is a local administrator), NetworkMonitor **stops collecting**
  from that server until an administrator explicitly accepts the risk in NetworkMonitor.
- Use separate accounts for separate tiers if your policy asks for it (for example, domain controllers and member
  servers).

## 2. Local groups on the servers (one GPO)

Use one GPO linked to the servers' OU: *Computer Configuration › Preferences › Control Panel Settings › Local Users
and Groups*. Add the account to these built-in local groups (action *Update*, add member):

| Local group | Why |
|---|---|
| Remote Management Users | WinRM access |
| Performance Monitor Users | performance counters (CPU, memory, network) |
| Event Log Readers | System and Application event logs |

On domain controllers these groups are domain-wide built-in groups: add the account to them once in *Active Directory
Users and Computers › Builtin*.

## 3. WMI namespace read access

The account needs **Enable Account** and **Remote Enable** (both read-only) on these WMI namespaces:

| Namespace | Needed for |
|---|---|
| `root\cimv2` | operating system, volumes, services, processes, network adapters, event logs |
| `root\default` | registry reads for "pending reboot" |
| `root\MSCluster` | failover clusters only (section 8) |

On one server: `wmimgmt.msc` › *WMI Control* › *Properties* › *Security* › select the namespace › *Security* › add the
account › allow *Enable Account* and *Remote Enable* › *Advanced* › *This namespace and subnamespaces*. To roll it out
to many servers, use your own GPO startup script or configuration tool. NetworkMonitor does not ship a script that
changes access rights.

## 4. WinRM over HTTPS

- Enable the WinRM service and an **HTTPS listener (port 5986)** with a certificate from your internal CA, for example
  through GPO auto-enrolment and *Computer Configuration › Administrative Templates › Windows Components › Windows
  Remote Management › WinRM Service › Allow remote server management through WinRM*.
- Windows Firewall: allow TCP 5986 **only from the NetworkMonitor server's address**.
- HTTP (5985) is refused by NetworkMonitor by default. Basic authentication is used only over HTTPS and only for local
  accounts, and only if you enable it on the WinRM service yourself.

## 5. Kerberos (the default sign-in)

- Add servers to NetworkMonitor by their **DNS name (FQDN)**, not their IP address. Kerberos needs the name.
- The NetworkMonitor server's clock must be within 5 minutes of the domain controllers.
- **Finding the domain controllers (KDC).**
  - If **Kerberos sign-in to the NetworkMonitor web interface (SSO) is off**, NetworkMonitor finds the KDCs of the
    account's realm through DNS by itself.
  - If **SSO Kerberos is on**, DNS lookup of KDCs is off for the whole NetworkMonitor process: Kerberos has one such
    setting per process, and the SSO configuration sets it off. In that case **enter the KDC (one or more domain
    controllers) in the WinRM credential**. Without it, the credential shows a warning, and the connection test fails
    with "Kerberos sign-in for the NetworkMonitor web login is on, so domain controllers are not looked up in DNS: enter
    the KDC (a domain controller) in this credential".
- **Nested realms.** If a WinRM realm is the parent domain of the SSO realm (for example WinRM realm `EXAMPLE.COM`
  and SSO realm `CORP.EXAMPLE.COM`), the generated `krb5.conf` also maps the SSO domain to the SSO realm, with a
  comment line saying why. Hosts in `corp.example.com` keep the SSO realm, and hosts elsewhere in `example.com` use
  the WinRM realm. You do not need to do anything for this.
- NTLM is off by default in NetworkMonitor (Settings › Protections). Prefer Kerberos.
- On a native Windows installation of NetworkMonitor, the service can run as a **gMSA**, and the WinRM credential can
  use "the service's own identity". No password is stored in that case.

## 6. What not to do

- Do not use an administrator account "to make it work". The steps above are enough for every value NetworkMonitor
  reads. If something is denied, the bind preview names the exact right that is missing.
- Do not open WinRM to the whole network.

## 7. Check

**On the server (optional, read-only):** run `deploy/windows-read-access/Test-NetmonReadAccess.ps1` in PowerShell as
an administrator of that server, for example `.\Test-NetmonReadAccess.ps1 -Account EXAMPLE\svc-netmon-read
-NetworkMonitorAddress 10.0.0.15`. **It changes nothing**: it only reads (Get-* cmdlets, WMI reads, and the read-only
method that returns a namespace's access list), connects to no other computer and prints no secret. A test in the
NetworkMonitor repository fails if a writing command ever appears in it. It checks:
- the WinRM service, the HTTPS listener on 5986 and its certificate (name, expiry), and that unencrypted traffic and
  Basic authentication are off;
- the firewall rule for 5986 and its address scope;
- the account's direct membership of the three groups in section 2, and that it is not in a privileged group;
- Enable Account + Remote Enable on `root\cimv2`, `root\default` and (when present) `root\MSCluster`;
- on a cluster node, `Get-ClusterAccess` (read-only, never full).

It prints a PASS / WARN / FAIL table and exits with 0 (all pass), 1 (warnings), 2 (a failure) or 3 (it could not run).
Membership through domain groups is reported as a warning, not expanded: the connection test below gives the final
answer.

**In NetworkMonitor:** *Settings › Connection profiles › (the WinRM profile) › Test* against one server by FQDN. Every step
should pass:
1. resolve
2. connect
3. tls
4. auth
5. identify
6. query
7. privileges — "read only"

A failing step names the cause, for example "not in Remote Management Users", "namespace access denied",
"clock_skew" or "kdc_required_with_sso".

## 8. Failover clusters (S4)

In addition, on the cluster:
- Give the same account **read-only cluster access**. Run `Grant-ClusterAccess -User <DOMAIN\svc-netmon-read>
  -ReadOnly` once, as a cluster administrator. Read-only is that cmdlet's default level.
- Add the `root\MSCluster` row of section 3 on every node.
- Never grant `-Full` cluster access. NetworkMonitor treats full access as able to change the cluster, and stops
  collecting until the risk is accepted.

NetworkMonitor reads the cluster **through its nodes**, never through the cluster name. Every node therefore needs
sections 2–4.
