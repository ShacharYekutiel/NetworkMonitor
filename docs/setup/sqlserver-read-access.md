# SQL Server: read-only access for NetworkMonitor

For the SQL Server DBA. Hebrew version: `sqlserver-read-access.he.md`.
Contract: `docs/architecture.md` § IT.10 (S5), data-model.md / api.md § [infra-S5].

NetworkMonitor reads SQL Server **without an agent and read-only**. It connects over TDS (encrypted, TLS 1.2), signs
in once, and sends only fixed catalog statements: `SERVERPROPERTY`, `sys.databases`, the `sys.dm_*` views, and in
`msdb` the backup history and the Agent job history. It never reads user tables, never sends text from the web UI, and
never changes anything. The login is the real control: create it with the grants below and nothing else.

Every step below is done **by you**. NetworkMonitor never creates logins, users or permissions.

> Status (2026-12-06): written against the S5 build (stub server and the 2017–2025 containers). Items marked
> **unverified** are checked at the owner's test round (`docs/dev/infra-s5-stop.md`). SQL Server 2017 and later are in
> Microsoft support; 2016 works as "best effort". `CONNECT ANY DATABASE` exists from SQL Server 2014.

## 1. The login

Choose one:

- **SQL Server login** (the tested path; the server must use mixed-mode authentication):
  ```sql
  CREATE LOGIN [netmon_ro] WITH PASSWORD = N'<typed here only>', CHECK_POLICY = ON, DEFAULT_DATABASE = [master];
  ```
  Type the password only in SSMS and, later, in NetworkMonitor's credential form. Never in a ticket, a chat or a script
  file you keep.
- **Windows login for Kerberos**, for example the domain account of the Windows guide (`windows-read-access.md`):
  ```sql
  CREATE LOGIN [CORP\svc-netmon-read] FROM WINDOWS WITH DEFAULT_DATABASE = [master];
  ```
  Kerberos through NetworkMonitor's SQL client is **unverified** on real servers (section 4).

## 2. Server-level grants (exactly three)

```sql
GRANT VIEW SERVER STATE    TO [netmon_ro];  -- the sys.dm_* views (sessions, waits, counters, AG state)
GRANT VIEW ANY DEFINITION  TO [netmon_ro];  -- metadata of every database
GRANT CONNECT ANY DATABASE TO [netmon_ro];  -- open each database for its size and log use (2014+)
```

On SQL Server 2022 and later `VIEW SERVER STATE` still works and covers the newer split permissions
(`VIEW SERVER PERFORMANCE STATE`, `VIEW SERVER SECURITY STATE`). Granting those instead is also fine: NetworkMonitor
counts **every `VIEW …` permission** as read.

## 3. `msdb`: backups and Agent jobs

```sql
USE [msdb];
CREATE USER [netmon_ro] FOR LOGIN [netmon_ro];
ALTER ROLE [SQLAgentReaderRole] ADD MEMBER [netmon_ro];  -- SQL Agent's reader role (not on Express: no Agent)
GRANT SELECT ON [dbo].[backupset] TO [netmon_ro];         -- last full / differential / log backup per database
GRANT SELECT ON [dbo].[sysjobs] TO [netmon_ro];           -- the job list (not on Express)
GRANT SELECT ON [dbo].[sysjobhistory] TO [netmon_ro];     -- each job's last run (not on Express)
```

On Express, skip the `SQLAgentReaderRole`, `sysjobs` and `sysjobhistory` lines; NetworkMonitor skips the jobs query on
Express.

The Agent jobs query reads the tables `msdb.dbo.sysjobs` and `msdb.dbo.sysjobhistory` directly. Microsoft's SQL Agent
roles (`SQLAgentReaderRole` included) do **not** grant `SELECT` on these tables (they read through `sysjobs_view` and
the `sp_help_job…` procedures), so without the two `GRANT SELECT` lines the "Agent jobs" set fails with
`SQL error 229: The SELECT permission was denied on the object 'sysjobs', database 'msdb', schema 'dbo'.`

Good to know: Microsoft's `SQLAgentReaderRole` includes `SQLAgentUserRole`, so this login can also create and manage
SQL Agent jobs of its own (they run with the login's own rights only). NetworkMonitor only reads: it never creates or
changes jobs. The connection test (and the login's rights check) shows this as an **information** line, not a warning;
it never blocks collection. If your policy forbids even that, tell the team before you leave the role out.

## 4. Connection

- **Encryption is always on.** NetworkMonitor asks for encryption ("mandatory", TLS 1.2 inside TDS). The server needs a
  certificate: issued by your internal CA (paste the CA certificate into the credential if NetworkMonitor does not
  already trust it), or the server's own certificate pinned by its SHA-256 fingerprint (the connection test offers it).
- **TDS 8 / "strict" encryption is not supported yet.** A server set to *Force Strict Encryption* fails the connection
  test at the `tls` step with "Strict encryption (TDS 8) is not supported by NetworkMonitor yet." Leave that setting off on the servers
  NetworkMonitor reads.
- **Firewall:** TCP 1433 (or the instance's port) from the NetworkMonitor server. For a named instance without a fixed
  port, also UDP 1434 (SQL Server Browser), and tick "Find the port through the SQL Server Browser (UDP 1434)" in the credential.
- **Kerberos:** the device is entered by its **FQDN**; NetworkMonitor asks for the SPN `MSSQLSvc/<FQDN>:<port>`. The SQL
  Server service account must have that SPN registered. To look without changing anything:
  `setspn -Q MSSQLSvc/sql01.corp.example:1433`. Registering a missing SPN is your change (`setspn -S`), not
  NetworkMonitor's. Which SPN form a named instance reached through the Browser needs is **unverified**.
- **NTLM** is refused unless the protection "Allow NTLM" is switched on; use a SQL login or Kerberos instead.

## 5. What not to grant

NetworkMonitor checks the login's rights at the connection test, at the bind preview, at the first connection of a
session and once a day. Anything below makes the check report **"more than read rights"**, and with the protection
"Block SQL Server logins that can change the server" ON (the default) the instance collects nothing until an
administrator accepts the risk:

- any fixed **server role**: `sysadmin`, `serveradmin`, `securityadmin`, `setupadmin`, `processadmin`, `diskadmin`,
  `dbcreator`, `bulkadmin`;
- any **server permission** other than `CONNECT SQL`, `CONNECT ANY DATABASE` and the `VIEW …` permissions: for example
  `CONTROL SERVER`, `ALTER ANY LOGIN`, `ALTER ANY DATABASE`, `IMPERSONATE ANY LOGIN`, `ALTER SETTINGS`, `SHUTDOWN`;
- in **any** database: membership of `db_owner`, `db_ddladmin`, `db_datawriter`, `db_securityadmin` or
  `db_accessadmin`, or a database permission other than `CONNECT`, `SELECT`, `SHOWPLAN` and the `VIEW …` permissions
  (for example `EXECUTE`, `INSERT`, `ALTER`, `CONTROL` granted on the whole database).

Also do not add the login to `db_datareader` or grant `SELECT` on whole databases: the check counts that as read,
but NetworkMonitor does not need your data and should not be able to read it.

What the check does **not** see: object-level grants (for example `SELECT` on `msdb.dbo.backupset`, or `EXECUTE` on
a single procedure) — they are not reported, in either direction. Databases named by the setting "Databases the SQL
rights check skips" (owner item 40, empty by default) are not entered at all, so excess rights inside them are not
found.

## 6. Check before you add it to NetworkMonitor

`deploy/sqlserver-read-access/check-netmon-login.sql` is a **read-only** report. Open it in SSMS connected as an
administrator, set the login name in the `DECLARE @login` line under the header, and run it as
one batch. It:
- lists the login, its server roles and server permissions, its `msdb` user, roles and the `SELECT` grants on
  `backupset`, `sysjobs` and `sysjobhistory`;
- lists, in every online database, the login's user, roles and database permissions;
- repeats the product's own check **as the login** (`EXECUTE AS LOGIN … REVERT`, the same statements NetworkMonitor
  sends), and ends with one line: `RESULT: READ-ONLY`, `RESULT: EXCESS (…)` or `RESULT: MISSING (…)`
  (or `RESULT: NOT CHECKED AS THE LOGIN` when impersonation was refused).

It contains no password, creates nothing, grants nothing and changes nothing. If impersonation is refused (a Windows
login whose domain the server cannot reach), the first part still runs and the last part says so.

## 7. Check in NetworkMonitor

Settings › Connection profiles › Add profile › kind **SQL Server** (or on the device: Edit › SQL Server credentials),
then the SQL Server connection test ("Test SQL Server connection") to the server's FQDN. Expected: every step passes (resolve / connect / tls / login / about /
privileges), and "Login rights" reads "The SQL login has read rights only".
