# NetworkMonitor 1.8.1 — security hardening

1.8.1 adds protections found worth having in two security reviews of 1.7.0 and 1.8.0 (no critical or high
findings). Every protection is **on by default** and has an **off switch**. Where a protection changes what an
existing installation does, the upgrade keeps the earlier behaviour (decided from the database by migration `0028`,
never guessed) and the setting is visible so an administrator can switch either way.

API details: [api.md § 1.8.1](api.md#181-release-181-contract-security-hardening). Data model:
[data-model.md § 1.8.1](data-model.md#181-security-hardening-settings-and-migration-0028).

## Behaviour changes

| # | Change | Default | Off switch / keep the old behaviour |
|---|---|---|---|
| 1 | **Request size limit.** A request body larger than the limit is refused (`413`) before anything else is done with it, also for requests that are not logged in. | 2 MiB | `NETMON_MAX_BODY_BYTES` (bytes; `0` = no limit). A process setting: it must hold before anyone has logged in. |
| 2 | **Egress filter everywhere.** The filter that since 1.4.1 protects webhook / Teams channels and HTTP sensors now also covers the SMTP server, Active Directory servers, SIEM / syslog / trap forwarding targets and the Telegram API base: names are resolved once and the connection goes to the checked address. It also recognises more forms of the cloud-metadata and loopback addresses (IPv6 metadata, IPv4 addresses written as IPv6). Private networks are never blocked and device monitoring is not filtered. | on (targets on this server blocked) | Settings › General › Security: *Allow monitoring and notification targets on this server (loopback)*. Link-local / cloud metadata stay blocked always. **Upgrade:** turned on automatically when the SMTP server, an AD server or a SIEM target is on this server (the server log names them). |
| 3 | **Connection tests keep stored secrets.** Testing a saved connection profile uses its stored secret only against a device that uses the profile (directly or through its group). Testing against a typed address, or a device that does not use the profile, needs the secret entered again in the test. The same applies to the Active Directory test when it targets other servers than the saved ones. | on | none needed: entering the secret in the test dialog is the way to test other targets. |
| 4 | **Password change and "log out everywhere" end API tokens too.** Changing your password, an administrator resetting it, and "log out everywhere" revoke the user's API tokens (audited per token). | on | a checkbox in the same dialog (`revoke_api_tokens: false`) keeps them. |
| 5 | **Unknown senders of syslog and traps.** A new installation drops messages from addresses that are not a device: they do not appear under Syslog or Traps. The sender itself is still listed under Logs › *Unknown sources*, marked as dropped, with the number of dropped messages and when it was first and last seen (never the message content), and the ingest status shows how many senders are being dropped. To keep a sender's messages, add the device (or *Assign to device* on that page, which adds the address to an existing device): its next messages are stored. Messages dropped before that are not recoverable. To store everything from unknown senders instead, switch the policy to Store. At most 1000 dropped senders are listed (`ingest_dropped_sources_max`). | new installs: drop; **upgrades: keep storing** (no change) | Settings › Traps & syslog › *Messages from unknown sources*: Store / Drop. |
| 6 | **Secrets in HTTP sensor URLs.** User name / password in the URL and token-like query values are shown as `***` to viewers (API, exports, live updates); status and event texts never contain them. Administrators see the full URL. | on | none (administrators always see the full value). |
| 7 | **Login throttling per user name.** Besides the limits per address, repeated failed logins for one user name (from any addresses) slow further attempts for that name down: they are answered one at a time after a short, growing delay (at most 10 s). This is never a lockout: the right password still signs in, and an unknown user name behaves exactly like an existing one. | after 5 failures in 15 min | Settings › General › Security: *Slow down logins for a user name after N failures* (`0` = off). |
| 8 | **Order of checks.** A request that is not logged in gets "not logged in" before anything reveals which features are turned on. The API documentation (`/api/docs`, `/api/openapi.json`) needs a login. The server no longer names its web server software in a response header. | on | none. |
| 9a | **No plaintext copies of secrets.** Since 1.4.2 every secret (SNMP communities and v3 keys, SMTP password, channel tokens and URLs, trap credentials, discovery credentials) had an encrypted copy, and a plaintext copy was kept for a rollback to 1.4.1. 1.8.1 removes the plaintext copies; secrets are stored encrypted only. Webhook URLs and header values are now write-only in the API, like the Teams URL and the Telegram bot token. | on | `netmon secrets restore-plaintext` (only needed before rolling back to 1.4.1). |
| 9b | **One-time setup token.** Until the first administrator exists, the setup page asks for a one-time token that only someone with access to the server can read: it is printed once in the server log and stored in the file `setup-token` in the data directory. It is deleted after the setup. | on | `NETMON_SETUP_TOKEN_REQUIRED=0` (automated installations that create the first administrator themselves), or `NETMON_SETUP_TOKEN=<value>` to set the token to a known value. |
| — | **Clean errors for invalid input.** Values the database cannot store (for example a NUL character) are answered `400` instead of an internal error. | on | none. |

## Configuration backups: secrets that were stored in clear text

**What was wrong.** Configuration backups remove secrets before a version is stored, line by line. Some secrets can
only be recognised from where they stand in the configuration, not from the line alone. Up to 1.8.0 these were
stored in clear text in the database:

- **FortiGate:** SNMP community names, and the private keys of local certificates and SSH keys (they span several
  lines).
- Smaller gaps in other drivers: SNMP communities given for trap receivers (Aruba CX, ArubaOS-Switch, Comware,
  Check Point, MikroTik), HSRP / VRRP / NHRP authentication strings (Cisco), WireGuard preshared keys and BGP keys
  (MikroTik), NTP keys (ArubaOS-Switch, Onyx), and on Cisco an `enable password` with a privilege level.

**What 1.8.1 does.** The masking now follows the structure of the output (blocks, values over several lines,
entries of JSON and YAML configurations) and removes these secrets too. Private keys in PEM form are removed for
every driver. When the output has a shape the backup cannot follow, it removes more rather than less, and the
backup status says that part of the output was only partially understood. Removed secrets are replaced by the
same placeholder as before, so a change of only a secret is still not reported as a configuration change.

**Versions already stored are re-masked at the upgrade.** After the first start of 1.8.1 a background task
rewrites every stored version through the new rules (it does not delay the start). Version numbers, dates and the
order of versions stay as they were, and the first backup after the upgrade does not report a configuration change
for a device that did not change. When it has finished, the event log and the audit log say how many versions of
how many devices were changed (counts only). Not rewritten: versions stored while *Mask secrets* was turned off
(the administrator chose to keep secrets), and versions of a driver this release does not know.

**If you exported or downloaded backups before upgrading, treat the SNMP communities in them as exposed and
consider changing them** — FortiGate in particular, and the private keys of FortiGate local certificates and SSH
keys. The same applies to copies that left the server in other ways before the upgrade: database backups and
dumps, the ZIP export, single-version downloads, and answers of the assistant that quoted a configuration. Only
administrators can view, download or export configurations; viewers never could.

## After upgrading — what to check

1. **Server log at the first start.** If it reports that *Allow targets on this server (loopback)* was turned on, or
   that monitoring / notification targets are blocked by the egress filter, review the named targets.
   When the upgrade turned the setting on, Settings › General › Security also says so, with the time and the
   targets it found (server and port only); the notice goes away once an administrator saves the setting.
2. **Email, Active Directory sign-in and SIEM forwarding.** Run *Send test email*, the Active Directory test and the
   SIEM forwarding test once.
3. **Webhook channels.** The URL is no longer shown after saving (only its host). Keep a copy of the URL where you
   keep other secrets; to change it, enter the new URL.
4. **API tokens.** Automation that uses an API token stops working after its owner changes the password or logs out
   everywhere (unless the owner keeps the tokens). Create a new token if needed.
5. **Connection profile tests.** Testing a profile against a device that does not use it, or against a typed address,
   now asks for the secret.
6. **Very large requests.** If an integration sends request bodies larger than 2 MiB, raise `NETMON_MAX_BODY_BYTES`.
7. **Configuration backups.** Check the event log for *Stored configuration backups were re-masked* (it appears
   when stored versions changed). If backups were exported or downloaded earlier, see *Configuration backups:
   secrets that were stored in clear text* above. A backup status that says part of the output could not be
   followed means the stored version has more removed than the secrets alone; tell us the device type.
8. **Rollback to 1.8.0** needs nothing: 1.8.0 reads the encrypted secrets and the settings as 1.8.1 left them.
   A rollback to 1.4.1 needs `netmon secrets restore-plaintext` first (as before). Configuration versions
   re-masked by 1.8.1 stay masked after a rollback; the first 1.8.0 backup of a device may then record one
   change where 1.8.0 removes less.

## New installations

The setup page asks for the setup token. Find it in (log line *Initial setup is waiting for its first administrator*):
- Docker: `docker compose -f deploy/docker-compose.yml exec netmon cat /data/setup-token`, or
  `docker compose -f deploy/docker-compose.yml logs netmon | grep 'setup token'` (file `/data/setup-token` in the
  volume `netmon_netmon-data`);
- Production server: `cd /opt/netmon/deploy/production && sudo docker compose --env-file release.env exec netmon cat /data/setup-token`
  (`bootstrap.sh` prints it);
- Linux service: `sudo cat /var/lib/netmon/setup-token`, or `sudo journalctl -u netmon | grep 'setup token'`
  (`install.sh` prints the command);
- Windows service: `Get-Content "$env:ProgramData\NetworkMonitor\setup-token"` (elevated), or
  `C:\ProgramData\NetworkMonitor\logs\service.log` (`install.ps1` prints the path).

Automated installations preset it: `NETMON_SETUP_TOKEN=<value>` in `deploy/.env` (Docker) or
`/etc/netmon-gitops/app.env` (production server), `install.sh --setup-token <value>`, `install.ps1 -SetupToken <value>`.
Details: [deploy/README.md](../deploy/README.md#first-run-the-setup-token-181).

## Syslog over TCP

The syslog receiver listens on TCP (RFC 6587 framing) as well as UDP, on `NETMON_SYSLOG_TCP_PORT` (default: the same
port as UDP, 514; 1514 inside the container), and only while the **Syslog** feature is on. Docker publishes the
port in any case, so a port scan can see 514/tcp open on the host while the feature is off: Docker accepts the
connection and closes it because nothing listens behind it. Not using syslog over TCP: remove the `514:1514/tcp`
line in a compose override, or set `NETMON_SYSLOG_TCP_PORT=0` (native installations).

## Network: an important port gets its interface sensor

Fix: since 1.7.0 a port could be marked *important* on the device's Ports tab, but its interface sensor appeared only
after the device template was applied again. Now marking a port important creates the port's interface sensor at
once — the one the device's template defines for interfaces (the generic SNMP interface sensor when the device has
no template) — with impact *critical*; a sensor that already exists is kept and raised to *critical*, never
duplicated. Removing the mark deletes the port's interface sensor and its history, also one a template created,
after a confirmation that says so; returning the port to *automatic* keeps the sensor only when the important-port
criteria make the port important. Ports that are important by the criteria alone are not affected. Re-applying the
template neither duplicates the sensor nor removes it. Switch: Settings › General › Important ports › *Create and
remove the interface sensor with the mark* (on by default; off = the 1.8.0 behaviour). API:
[api.md § 1.8.1 Important port](api.md#181-important-port-automatic-interface-sensor).

## Not changed

Requests that change data and carry no `Origin` header (non-browser clients) are not subject to an additional CSRF
check; browsers always send `Origin` on such requests, and the session cookie is `SameSite=Strict`.

## Known issue: assistant endpoint URLs and the stored AWS credentials

An administrator can change the assistant's Bedrock endpoint URLs (*Endpoint URL*, *Control endpoint URL*, the Roles
Anywhere endpoint and the Knowledge Base endpoint) without entering the stored AWS credentials again. The next
connection test or assistant call then sends requests signed with those credentials, and a stored session token
itself, to the new address. The secret access key and the certificate key never leave the server, but a signed
request can be replayed to AWS for a short time. This also happens on *Test* with an unsaved URL. Only an
administrator can do this. A saved change is written to the audit log; a test with an unsaved URL is not.

Until the fix: give the administrator role only to people who may hold the assistant's AWS credentials, and review
the audit log for changes to the assistant settings. 1.9.0 requires the stored credentials to be entered again
whenever one of these URLs is added or changed (clearing a URL back to the AWS default needs nothing).
