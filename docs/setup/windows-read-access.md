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
| `root\cimv2` | operating system, volumes, services (also section 3.1), processes, network adapters, event logs |
| `root\default` | registry reads for "pending reboot" |
| `root\MSCluster` | failover clusters only (section 8) |

On one server: `wmimgmt.msc` › *WMI Control* › *Properties* › *Security* › select the namespace › *Security* › add the
account › allow *Enable Account* and *Remote Enable* › *Advanced* › *This namespace and subnamespaces*. To roll it out
to many servers, use your own GPO startup script or configuration tool. NetworkMonitor does not ship a script that
changes access rights.

### 3.1 Service Control Manager: read access to the service list

The "Automatic services stopped" sensor and the services picker read `Win32_Service`. Behind it, Windows asks the
**Service Control Manager (SCM)** for the list of services, with the account's own rights. On a default server the
SCM lets every authenticated user *connect*, but lets only interactive (console or RDP) and service sign-ins
*enumerate* the services. A remote sign-in such as WinRM, with an account that is not an administrator, therefore
gets **access denied**. The WinRM connection test and the bind preview say so with "The account may not list the
Windows services". CPU, memory, volumes and uptime are not affected.

To allow it, add **one access entry (ACE) with read rights only** for the NetworkMonitor account to the SCM's security
descriptor. Use a domain group that holds the account (for example `NetworkMonitor Readers`), or the account itself.

**The rights in the entry: `CC LC RP RC`, nothing else.** On the SCM object these letters mean:

| Letter | SCM access right | Effect |
|---|---|---|
| `CC` | `SC_MANAGER_CONNECT` | connect to the SCM |
| `LC` | `SC_MANAGER_ENUMERATE_SERVICE` | list the services and their status |
| `RP` | `SC_MANAGER_QUERY_LOCK_STATUS` | read the SCM's lock status |
| `RC` | `READ_CONTROL` | read the SCM's security descriptor |

These are exactly the rights the default descriptor already gives interactive and service sign-ins (`IU` and `SU`):
the entry gives the account no more than a user signed in at the console has.

**Never** put `DC` (create services), `SW` (lock the service database), `WP` (change the boot configuration), `DT`,
`SD` (delete), `WD` (change permissions), `WO` (change owner), or a generic right (`GA`, `GW`, `GX`, `KA`) in this
entry. No service can be started, stopped or reconfigured through it.

> **Warning: MERGE the entry into the server's existing descriptor. Never replace the descriptor.** `sc.exe sdset`
> **replaces the whole descriptor** with the string you give. A string that is missing the existing entries
> removes the access of Administrators, SYSTEM and the other built-in accounts to the Service Control Manager, and
> can make the server unmanageable. Always start from the server's own `sdshow` output, and save it first.

On each server, as an administrator:

1. **Find the SID** of the group or account. *PowerShell* (read-only):
   ```powershell
   (New-Object System.Security.Principal.NTAccount('EXAMPLE\NetworkMonitor Readers')).Translate([System.Security.Principal.SecurityIdentifier]).Value
   ```
   Use the SID (`S-1-5-21-…`) in the entry, not the name.
2. **Back up the current descriptor** and keep the file. *Command Prompt (cmd.exe), elevated* — not PowerShell:
   `%COMPUTERNAME%` is a cmd variable, and in Windows PowerShell 5.1 `>` writes the file as UTF-16:
   ```cmd
   mkdir C:\Admin
   sc.exe sdshow scmanager > C:\Admin\scmanager-sddl-%COMPUTERNAME%.txt
   ```
   (Use any existing folder instead of `C:\Admin` if you prefer.) `sdshow` prints an **empty line first**, then the
   descriptor: the file's **non-empty line** starts with `D:` (the access list) and usually continues with `S:` (the
   audit list).
3. **Build the new string**: copy that non-empty line exactly, and insert the new entry at the end of the `D:` part,
   that is, just before `S:`. If there is no `S:` part, insert it at the end of the line. Only add; change nothing
   else:
   ```text
   before:  D:(A;;CC;;;AU)…(A;;KA;;;BA)…S:(AU;FA;KA;;;WD)…
   after:   D:(A;;CC;;;AU)…(A;;KA;;;BA)…(A;;CCLCRPRC;;;S-1-5-21-1111111111-2222222222-3333333333-4444)S:(AU;FA;KA;;;WD)…
   ```
   (`…` stands for the entries already on your server, which differ by version. Keep all of them exactly.)
4. **Apply** the whole new string, in quotes, on one line. *Command Prompt (cmd.exe), elevated*:
   ```cmd
   sc.exe sdset scmanager "D:(A;;CC;;;AU)…(A;;CCLCRPRC;;;S-1-5-21-…)S:(AU;FA;KA;;;WD)…"
   ```
   `sc.exe` answers `[SC] SetServiceObjectSecurity SUCCESS`. The change is stored by Windows and stays after a
   restart; it applies at once, with no restart of the WMI or WinRM service.
5. **Check**: `sc.exe sdshow scmanager` (cmd) shows the new entry exactly once, and every entry from the backup is
   still there. Then run the connection test in NetworkMonitor again (section 7).

**Rollback** (*Command Prompt, elevated*): apply the saved non-empty line again:
```cmd
sc.exe sdset scmanager "<the non-empty line from C:\Admin\scmanager-sddl-%COMPUTERNAME%.txt>"
```

**Group membership and Kerberos:** if you granted the entry to a group and only now added the account to that group,
the account's Kerberos ticket still lacks the group until the account gets a new ticket (a new sign-in, or the
ticket cache is purged). The access can keep failing until then (typically up to the ticket's lifetime, 10 hours by
default). With NTLM, the change applies from the next connection.

**Individual services: start mode and third-party services.** The SCM entry lets the account list the services and
their state. The **start mode** of each service (which the "Automatic services stopped" sensor needs) is read from
that service's own configuration, which needs `SERVICE_QUERY_CONFIG` on **that service**. Windows' own services
usually allow it to authenticated users, but services with a default descriptor — typically third-party services —
often allow it only to interactive and service sign-ins (`IU`, `SU`). For those, a remote non-administrator is
likely to get the service without its start mode, or not at all. This is expected from the default descriptors but
**not yet verified** on a lab server: the list may therefore be incomplete for such services even after the SCM
step.

If you need those services too (optional):
- per service, merge one read entry into **that service's** descriptor, with exactly the same backup / merge /
  apply / rollback steps as above (cmd, elevated), using the service's name instead of `scmanager`:
  ```cmd
  sc.exe sdshow <ServiceName> > C:\Admin\<ServiceName>-sddl-%COMPUTERNAME%.txt
  sc.exe sdset <ServiceName> "D:…(A;;CCLCRC;;;S-1-5-21-…)S:…"
  ```
  **Never copy the SCM entry above (`CCLCRPRC`) onto a service.** On a **service** object (unlike the SCM) `RP` is
  `SERVICE_START` and `WP` is `SERVICE_STOP`: the per-service entry is only `(A;;CCLCRC;;;<SID>)`.
  On a **service** object these letters mean: `CC` query configuration, `LC` query status, `RC` read control —
  never `RP` (start), `WP` (stop), `DT` (pause), `DC` (change configuration), `CR` (send custom control codes
  128–255: a control right, not a read), `SD`, `WD`, `WO`. `LO` (interrogate) is not needed either;
- or, for many servers, Group Policy: *Computer Configuration › Windows Settings › Security Settings › System
  Services* › the service › *Define this policy setting* › *Edit Security*, and allow the group **Read** only. This
  policy sets the security of individual services (it does **not** cover the SCM itself), and replaces that
  service's descriptor with the one defined in the policy: start from the service's existing permissions.
  *Define this policy setting* also makes you choose the service's **startup mode** (Automatic / Manual / Disabled),
  and the policy enforces it. **Choose the service's CURRENT startup mode: otherwise the policy changes the startup
  mode of the monitored service, or disables it.**

**Many servers / Group Policy for the SCM:** we know of no Group Policy setting for the SCM's own descriptor (the
*System Services* policy above is per service). To roll the SCM entry out, use your own startup script or
configuration tool with the steps above (back up, merge, apply), per server: the existing descriptor can differ
between Windows versions, so do not copy one server's full string to another.

**Optional check from another computer** (*PowerShell*, with the monitoring account's credentials; read-only):
```powershell
Get-CimInstance Win32_Service -ComputerName srv01.example.com -Credential (Get-Credential EXAMPLE\svc-netmon-read) |
  Select-Object Name, State, StartMode | Sort-Object Name
```
The list should come back without "Access denied", and `StartMode` should be filled in (`Auto`, `Manual`,
`Disabled`) for the services you monitor. A service missing from the list, or with an empty `StartMode`, is one of
the per-service cases above.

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
  - This also applies when the servers are in **the same domain as SSO** (the usual case): enter the domain
    controllers in the credential, and NetworkMonitor adds them to the SSO realm's configuration without changing
    SSO's own settings. A credential whose user has no `@REALM` and no realm field uses the SSO realm, and its KDCs are
    added to that realm. (Version 1.9.0 ignored these KDCs and the test failed with "No KDC can be found for the
    realm"; fixed in the 1.9.0.x hotfix.)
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
"clock_skew" or "kdc_required_with_sso". If the privilege report says "The account may not list the Windows
services", do section 3.1.

## 8. Failover clusters (S4)

In addition, on the cluster:
- Give the same account **read-only cluster access**. Run `Grant-ClusterAccess -User <DOMAIN\svc-netmon-read>
  -ReadOnly` once, as a cluster administrator. Read-only is that cmdlet's default level.
- Add the `root\MSCluster` row of section 3 on every node.
- Never grant `-Full` cluster access. NetworkMonitor treats full access as able to change the cluster, and stops
  collecting until the risk is accepted.

- **Let the account see the cluster service.** `Win32_Service` lists a service only when the service's **own**
  security descriptor lets the account read it; the `SCMANAGER` change of section 3 does not cover that. A
  remote non-administrator is neither *Interactive* (IU) nor *Service* (SU), so a service without a read ACE for
  Authenticated Users or the account is silently left out: no error, 0 rows. If the bind preview says
  "The cluster service (ClusSvc) is not listed", merge one read entry into **ClusSvc's** descriptor on **every
  node**, as an administrator, with exactly the per-service steps of section 3.1 (backup, merge, apply,
  rollback): `sc.exe sdshow ClusSvc`, then `sc.exe sdset ClusSvc "D:…(A;;CCLCRC;;;<account SID>)S:…"`. **Not**
  the SCM entry of section 3.1 (`CCLCRPRC`): on a service `RP` is `SERVICE_START` and `WP` is `SERVICE_STOP`. `CC`
  query configuration, `LC` query status, `RC` read control only (never `RP`, `WP`, `DT`, `DC`, `CR`, `SD`, `WD`,
  `WO`; `LO` is not needed). Until then the sensor "Cluster service stopped" warns that the service is not visible, and the
  `windows_server` hint "cluster member" (also read from ClusSvc) stays off.
- **Cluster events** come from each node's **System** log (source `Microsoft-Windows-FailoverClustering`, errors
  and warnings). The account must be in **Event Log Readers** on every node (section 2), else Windows returns no
  rows, silently. A healthy cluster often has none in the first look-back (15 minutes, setting
  `infra_eventlog_lookback_s`): 0 events in the preview is normal.
- **Cluster disks and shared volumes**: a cluster without shared storage (an Exchange DAG, for example) has no
  cluster disk and no CSV: 0 rows is expected there.

What read-only cluster access does **not** show: Windows denies the cluster's own object (the WMI class
`MSCluster_Cluster`) as a whole to a read-only account. The bind preview then lists the query "Cluster" as
*Access denied* and says so in its notes; this is expected. Monitoring does not need it: nodes, votes, roles,
resources, the witness, networks, disks and events are read from the other classes. Not shown read-only:

| Not shown | Where it would come from | Read-only instead |
|---|---|---|
| Cluster FQDN | `MSCluster_Cluster.Fqdn` | the cluster device's name; created nodes take the seed's DNS suffix |
| Functional level | `MSCluster_Cluster.ClusterFunctionalLevel` | each node's highest version (Nodes table) |
| Quorum type | `MSCluster_Cluster.QuorumType` | the witness resource's type (File Share / Cloud / Disk witness) |
| Dynamic quorum on/off, the witness's vote | `DynamicQuorumEnabled`, `WitnessDynamicWeight` | node votes now vs configured (sensor "Cluster quorum"); the witness's state |

Reading them needs full cluster access (`Grant-ClusterAccess -Full`), which this guide does not recommend: the
account could then change the cluster, and NetworkMonitor blocks collection until that risk is accepted. With
read-only access the cluster-access check reads the note "cluster access unknown" (the security descriptor is in
the same class): expected.

NetworkMonitor reads the cluster **through its nodes**, never through the cluster name. Every node therefore needs
sections 2–4.
