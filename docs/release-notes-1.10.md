# NetworkMonitor 1.10.0: release notes

> Released 30 December 2026. New: shared AWS connections, VPC Flow Logs with search and the AWS inventory with a cloud
> map, search for on-prem flows, the Internet exposure view and a new-version check (all OFF by default); connection
> failures in plain words; monitoring that keeps running when the database holds a lock; Find across the system,
> Connection health, keeping a device template in sync and shared credential accounts for the infrastructure areas;
> help buttons on every form, and a Lenovo ENOS config-backup driver. Includes the 1.9.1 fixes. Detail: [architecture.md § 19](architecture.md#aws-1-10),
> [api.md § 1.10.0](api.md#aws-connections-1-10), [data-model.md § 1.10.0](data-model.md#aws-connections-1-10).
> What changes on upgrade, every new setting with its default, and rollback: [Upgrade notes](#upgrade-notes).

## Shared AWS connections (new)

A new tab, *Settings → AWS*, holds **AWS connections**: a named AWS identity (IAM Roles Anywhere certificate, access
key, or the server's own default credential chain), its region, proxy and endpoint overrides (for example interface
VPC endpoints). The assistant uses one of them to reach Amazon Bedrock; later AWS features use the same connections.

- **Optional role hop** per consumer: assume a role in another account (with an ExternalId), or another role of the
  same Roles Anywhere profile.
- **Test** shows each step (credentials, identity, hop, hop identity) and, when a step fails, hints with the exact
  values to compare: the trust anchor ARN (pasted once), the certificate CN, the issuer CN, `sts:SetSourceIdentity`
  on both sides, the ExternalId.
- **Expected IAM policies** renders the exact JSON with your real values.
- The Roles Anywhere certificate card moved to the connection: upload the issued certificate after *Generate CSR*
  without a key (also `.p7b`), copy a certificate from another connection.
- **Read-only toward AWS:** NetworkMonitor only reads. Every AWS request is checked against a read-only allowlist
  before it is sent; anything else is refused.

## VPC Flow Logs (new, part 2; feature `aws_flow_logs`, OFF by default)

Turn it on in *Settings → Features*; sources are added in *Settings → AWS → VPC Flow Logs*. Detail:
[architecture.md § 15.2](architecture.md#aws-flowlogs-1-10), [api.md](api.md#aws-flowlogs-1-10),
[data-model.md](data-model.md#aws-flowlogs-1-10).

- **Sources:** an S3 bucket (text files, plain or Hive-compatible folders, daily or hourly) or a CloudWatch Logs log
  group, read through one of the shared AWS connections with an optional role hop. **Discover** lists the flow logs
  of a connection and region and fills the form. VPC-, subnet- and ENI-level flow logs, the default format and
  custom formats (versions 2–5).
- **In the Flows page:** a new *AWS (VPC Flow Logs)* scope with Account / Region / VPC / Subnet / ENI filters,
  Accepted / Rejected traffic, top talkers (also grouped by CIDR block, ENI, subnet or VPC), applications / ports,
  conversations and a per-VPC / subnet / ENI breakdown.
- **Works with flow logs alone:** without the AWS inventory (or without `Describe*` permissions) the views use the ids
  in the records and CIDR blocks; with the inventory on they show names.
- **Test** names the failing step (connection, role hop, DescribeFlowLogs (optional), list, read, parse) with hints
  that carry your bucket, prefix, log group and role ARN; **Expected IAM policies** renders the exact JSON.
- **Nothing lost, nothing counted twice:** each source keeps a cursor (an object register for S3, an ingestion-time
  cursor for CloudWatch Logs), so a restart neither loses nor duplicates records. Every limit is a setting; skipped,
  late or truncated data is counted and shown on the source and on the Flows page.
- **Degradation banner** (AWS scope of the Flows page): when a source is in warning or error, or data of the selected
  range was skipped (objects older than the lookback, objects that could not be read, records AWS reported as
  skipped, parse errors, a limit reached), the page says so above the views, for example "Some data is missing in
  this range: 12 objects older than the lookback were skipped", with a link to the source for admins.
- **Read-only:** only `s3:ListBucket`, `s3:GetObject`, `logs:FilterLogEvents`, `ec2:DescribeFlowLogs` (optional) and
  the credential calls; the flow-log clients refuse anything else before it is sent.
- Not in 1.10.0: Transit Gateway flow logs, Parquet files, Firehose delivery, alert rules on traffic.
- Setup guide: [setup/aws-flow-logs.md](setup/aws-flow-logs.md) (Hebrew:
  [setup/aws-flow-logs.he.md](setup/aws-flow-logs.he.md)).
- Migration `0045_aws_flow_logs` (after `0044_aws_inventory`; both database modes). A rollback with sources
  configured is refused unless `NETMON_FORCE_DOWNGRADE=1`, which deletes the cloud flow data.

## Search VPC Flow Logs (feature `aws_flow_logs`, OFF by default; record storage OFF by default per source)

Search flow logs inside NetworkMonitor by names, IP, port and direction: no CloudWatch query, no ENI-id hunting, no
per-scan cost. Every search runs on NetworkMonitor's own database; nothing is sent to AWS. Detail:
[architecture.md § 15.2.21–15.2.33](architecture.md#aws-flow-search-1-10), [api.md](api.md#aws-flow-search-1-10),
[data-model.md](data-model.md#aws-flow-search-1-10).

- **Record storage per source.** In *Settings → AWS → VPC Flow Logs*, a source can keep every flow-log record as AWS
  wrote it (*Store records for search*, OFF by default). The source **Test** estimates the volume before you turn it
  on (records a day and the space at the retention). The source card shows the records stored today, the space they
  take and a warning when the daily budget is reached. Settings, each with its reason: retention (72 h), daily record
  budget per source (unlimited), compress after (6 h, TimescaleDB only: 8–15× smaller). The per-minute summaries keep
  working exactly as before, whatever the budget.
- **One search bar** above the Flows page (AWS scope) that applies to the whole page: the chart, top talkers,
  applications, conversations, the breakdown and the new **records table** (one row per AWS record; an address shows
  its instance name when known: `10.0.1.10 (web-1)`). Build a filter by picking a field and typing (autocomplete from
  the inventory: `web` → web-1, web-2, Subnet web-a), by clicking any value in a table (Alt-click excludes it), or by
  typing an expression with AND, OR, NOT and parentheses — an error is marked exactly where it is. Examples:
  `instance = web-1`, `dst_ip = 10.0.3.15 AND dst_port = 5432`, `dst_port IN (22, 3389) AND NOT src_ip = 10.0.0.0/8`.
- **Save and share:** filters saved by name; the filter is in the page URL (send the link, a colleague sees the same);
  CSV export (direct, or in the background for large results).
- **Requests vs replies.** When the filter narrows to one port or one conversation, a chart shows the requests and the
  replies over time; a window with requests and no or far fewer replies is red: "received 900 packets, sent 560
  replies (62%)". Click it to open the records of those minutes. With TCP flags in the format, connection attempts
  (SYN) without SYN-ACK are shown too. The red threshold is a setting (80 %).
- **Honest limits, on the page:** AWS counts packets per 1- or 10-minute window (not single packets; 1-minute windows
  recommended); no content; the cloud side only; AWS delivers with a few minutes' lag; NODATA / SKIPDATA windows are
  shown as missing data; records older than the retention can be filtered only by account, region, VPC, subnet, ENI,
  source and ACCEPT / REJECT (from the summaries), and the page marks that boundary; names need the AWS inventory.
- **Upgrade:** migration `0048_aws_flow_records` adds the record table (empty) and the per-source switch (OFF).
  Nothing changes until you turn storage on for a source.

## Internet exposure (Flows › AWS; setting `flows_exposure_enabled`, OFF by default)

**Nothing changes until you turn it on.** A new setting, **Show the Internet exposure view**
(`flows_exposure_enabled`, Settings › AWS › VPC Flow Logs › Limits, group "Internet exposure"), adds an **Internet
exposure** tab to Flows › AWS. It needs VPC Flow Logs on and at least one flow-log source with **Store records for
search** on; it reads only the stored records (nothing is asked of AWS). Detail:
[architecture.md § 15.2.36](architecture.md#aws-flow-exposure-1-10), [api.md](api.md#aws-flow-exposure-1-10).

- **Which of my ENIs do public addresses reach, and on which port?** One row per ENI, protocol and destination port
  for the page's time range: the target (instance name and ENI), the port, how many distinct public addresses tried,
  the ACCEPT / REJECT split (packets and bytes), the bytes and the first and last time seen.
- **Sensitive ports first** — remote access (SSH, RDP, VNC, WinRM, Telnet), Windows file sharing, databases, caches,
  search engines and the Docker API — marked with a sign and the word. The list is a setting (Sensitive ports).
- **Who knocked:** each row expands to its top public sources ("and 12 more"; how many is a setting, 5).
- **Open in search** puts the row's exact filter in the search bar with the same time range, so the records table shows
  exactly the records counted in the row; **Save filter** keeps it among your saved filters. **Export CSV** as
  everywhere (direct or as a background export).
- "Public" means: not a private range (10/8, 172.16/12, 192.168/16, CGNAT 100.64/10, IPv6 unique-local), not
  link-local, loopback, multicast or unspecified, and not inside your **Named CIDR blocks** (same settings card).
- **What it cannot tell:** it is the cloud side only; a flow log shows connection attempts, not whether a service was
  exploited; names need the AWS inventory. Traffic through a load balancer may show the balancer's address.
- Records AWS delivered late are counted too: they are real connection attempts.
- When no source stores records, the tab says so and how to turn storage on. While the setting is off, the tab is not
  shown and the page and its API are exactly as before. No migration.

## Search for on-prem flows (NetFlow, IPFIX, sFlow; setting `flows_device_search_enabled`, OFF by default)

**Search for on-prem flows is off by default; turn it on in Settings › Flows › "Search for on-prem flows".** While it
is off, the Flows page and its API are exactly as in 1.9. Once on, the Flows page's **On-prem** view (NetFlow v5 /
v9, IPFIX, sFlow) gets the same search as the AWS view, over the data NetworkMonitor already keeps — nothing new is
stored. The search limits (time limit, searches at once, CSV size) are on the same Settings › Flows tab while it is
on. Detail: [architecture.md § 15.2.34](architecture.md#device-flow-search-1-10),
[api.md](api.md#device-flow-search-1-10). No migration.

- **One search bar** above the page: pick a field and type (autocomplete from your devices and interfaces), click any
  value in a table (Alt-click excludes it), or type an expression with AND, OR, NOT and parentheses — an error is
  marked exactly where it is. Fields: source / destination / either IP or CIDR, ports and ranges, protocol,
  **exporter** (a device name or the exporter address) and **input / output interface** (ifName, ifAlias or ifIndex).
  Examples: `exporter = core-sw AND port = 443`, `out_if = Gi0/3 AND NOT ip = 10.0.0.0/8`,
  `dst_port IN (22, 3389)`.
- **Conversations per minute** table for the matching traffic, with the exporter, the interfaces in → out, the
  service port and the volume; CSV export (direct, or in the background for large results).
- **Save and share:** saved filters by name (kept apart from the AWS view's), the filter and the time range in the
  page URL, and a **Custom** time range next to the presets.
- **Honest limits, on the page:** on-prem flows are kept as summaries — per exporter and minute the top conversations
  (setting `flow_top_conversations`, 500); smaller flows are added to "other" and a filter cannot find them (the page
  shows how much traffic that is). Only the service port is kept (not the client's), no TCP flags, direction or
  accept / reject, and conversations are kept `flow_raw_retention_hours` (24 h): before that, the totals without a
  filter still cover the whole range. With sampling, volumes are estimates. No requests-vs-replies view on-prem.
- **With the search on and no filter, the page shows the same numbers as before**; the exporter and side selectors and
  the Interfaces tab are unchanged (new: the bar, the Custom range and clickable values).

## Ask the assistant about flows (no setting of its own)

**Nothing changes while the flow search is off.** When the assistant is on and **VPC Flow Logs** (`aws_flow_logs`) or
the **search for on-prem flows** (`flows_device_search_enabled`) is on, the assistant can read the flow search too —
read-only, with the same filter language, limits and permissions as the Flows page. Detail:
[architecture.md § 15.2.35](architecture.md#aws-flow-search-1-10). No migration.

- **Search flows:** "who talked to port 3343 in the last hour?", "top conversations of `exporter = core-sw AND
  out_if = Gi0/3` today" — a short summary (top talkers, applications or conversations and the totals), never a dump
  of records. It says how far back records reach and, on-prem, how much traffic is too small to search.
- **Requests vs replies** (AWS only): "are the requests on port 3343 being answered?" — the red windows as "received
  900, replied 560 (62%)", the minutes AWS did not deliver as **missing data** (never as zero traffic), and SYN
  without SYN-ACK when the records carry TCP flags. On-prem flows have no requests-vs-replies view, and the assistant
  says so.
- **Explain a filter:** where an expression is wrong (the exact position), which names are ambiguous and their
  candidates, and whether requests vs replies are available for it.
- The assistant never sees a bucket, prefix, log group, connection or key — the flow-log source by name only — and it
  treats names from AWS tags and device names as data, not instructions. Its searches share the page's time limit
  and "searches at once" limit (Settings › Flows / AWS).

## Connection failures in plain words

- Every connection failure the product shows — the connection-profile Tests (vCenter / ESXi, NetApp ONTAP,
  WinRM / PSRP, SQL Server, LDAP / Exchange, HTTP API, SSH, SNMP), the infra collection status, the sensor check
  results and the sensor page, the LDAP test, the SMTP test, the notification channel Tests (webhook, Teams,
  Telegram, email) and the assistant's Bedrock endpoint step — now names the **cause** (certificate not trusted /
  expired / for another name, TLS, proxy, DNS, refused, timeout, unreachable) and **what to check**, in English and
  Hebrew. For a certificate that is not trusted (a corporate or self-signed CA), the hint names `deploy/certs`
  (read from `/etc/netmon/certs`) or `NETMON_EXTRA_CA_FILE`, then a restart.
- On a sensor, the cause and hints appear on the sensor page (and in *Test* / *Run check now*) while the sensor is
  not up; sensor lists and dashboards are unchanged.
- Additive API fields only (`cause` / `hints`; see api.md "[1.10.0] Connection-failure causes"). **Sensor status
  messages are unchanged**, so alerts, notifications, webhooks, events, exports and reports read exactly as before.
- The `http_api` and `storage_api` connection Tests now fail the connect step for a name that does not resolve
  (it was an internal error, 500).
- Always on (no setting): it only adds the cause and the hints next to a failure that is already shown.

## AWS inventory and cloud map (new; feature `aws_inventory`, OFF by default)

Turn it on in *Settings → Features*; accounts are added in *Settings → AWS → AWS inventory*.

- **Accounts:** a 12-digit account id, one of the shared AWS connections and its access (direct, a role in the
  account with an optional ExternalId, or another role of the same Roles Anywhere profile), typed regions or all
  enabled regions. **Test** checks the identity, the regions, EC2 and every permission (a missing one is a warning);
  **Expected IAM policy** shows the exact read-only policy.
- **Inventory:** VPCs, subnets, route tables, internet / egress-only / NAT gateways, peering, transit gateways and
  attachments, ENIs (with their owner), instances, security groups and NACLs, refreshed every 15 minutes
  (configurable) or with *Refresh now*.
- **Cloud page** (menu *Cloud*): a structure map (account → VPC → subnets and gateways; click a VPC for its ENIs and
  instances), a searchable resource list and the changes between refreshes.
- **Correct by design:** a failed or truncated call never deletes and never records a change; a resource is deleted
  only after two complete refreshes without it, and kept 30 days so older flows keep its name.
- **New sensor** *AWS transit gateway attachment*: the attachment's state from the last refresh, no extra AWS call.
- **Flow logs** show ENI, subnet and VPC names from the inventory; without it they keep working with ids.
- **Read-only:** only EC2 `Describe*`, `DescribeRegions` and `sts:GetCallerIdentity`; anything else is refused before
  it is sent. Only AWS error codes are stored, never messages.
- Every limit is a setting. Setup guide: [setup/aws-inventory.md](setup/aws-inventory.md) (Hebrew:
  [setup/aws-inventory.he.md](setup/aws-inventory.he.md)).
- Not in 1.10.0: VPN / Direct Connect, VPC endpoints, alerts on AWS changes, changes in the device timeline.

<!-- infra: ש2 -->
## Find across the system (no toggle of its own)

Detail: [api.md "[idea-S2] Find across the system"](api.md#idea-s2-find-across-the-system).

- **What it does:** *Find* also searches the whole system by IP address or name: devices (with a mark for Windows
  servers), vCenter VMs and ESXi hosts, and the AWS inventory, each result with a link (the device page, the VM list,
  or the resource's panel on the cloud map). It reads only what NetworkMonitor already stores; nothing is asked of a
  monitored system or of AWS.
- **How to turn it on:** no switch of its own. "Across the system" appears under the search line while any
  infrastructure area or the AWS inventory is ON. Each part follows its own feature: VMs and ESXi hosts with
  virtualization, the Windows server mark with servers, AWS with the AWS inventory.
- **How it matches:** an IP address exactly; a name as a case-insensitive part of the name (at least 2 characters).
  A name that is not a MAC address searches the system; an IP address searches the port tables and the system.
- **A device monitored by name** (its host is a DNS name) is found by IP through the address its ping check last
  resolved that name to — no extra DNS lookups. So it needs a ping sensor and one ping check after the upgrade (or
  after a host change); when an IP finds nothing, the page says so.
- **Limits:** removed VMs, deleted AWS resources and ENIs by name are not listed (an ENI is found by its address);
  each part shows at most `infra_view_max_rows` results and says when it shows only the first ones.
- With every infrastructure area and the AWS inventory OFF, *Find* is exactly as before (MAC / IP over the port
  tables). No migration.

<!-- infra: ש4 -->
## Connection health (no toggle of its own)

Detail: [api.md "[idea-S4] Connection health"](api.md#idea-s4-connection-health).

- **What it does:** a new page, *Connection health* (menu), shows in one place the state of every connection
  NetworkMonitor holds to the outside: the AWS connections (last Test, error code, Roles Anywhere certificate
  expiry), the AWS inventory accounts (last refresh), the infrastructure collection per device and source (state,
  last success and attempt, error, failed sign-ins, the connection profile used or "manual") and the paused
  credentials, with a summary: OK, failing, paused, off, not tested.
- **Read only:** built from what is already stored; nothing is tested or asked of a monitored system from this page
  (each card keeps its own Test). No secret in any field; for AWS only error codes.
- **How to turn it on:** no switch of its own. The page and its menu entry exist while any infrastructure area or
  the AWS inventory is ON. Inventory accounts are listed with the AWS inventory; infrastructure rows and paused
  credentials with an infrastructure area.
- **Limits:** NetworkMonitor does not know when a password expires: the page shows "Unknown". A certificate is
  marked as expiring 30 days before it expires (`aws_cert_expiring_days`, default 30).
- With every infrastructure area and the AWS inventory OFF, the page and its menu entry do not exist; the menu,
  routes and API are exactly as before. No migration.

<!-- infra: ש5 -->
## Keep a device template in sync (per device, OFF by default)

Detail: [api.md "[idea-S5] Keep a device template in sync"](api.md#idea-s5-keep-a-device-template-in-sync),
[data-model.md](data-model.md#idea-s5-device_template_sync).

- **What it does:** after a template was applied to a device, disks, power supplies, fans, temperatures and other
  table rows that appear later get their sensors, exactly as the template creates them, marked **New**. Rows that
  are gone stop being sensors stuck in Down: their sensors are paused with "No longer present on the device", never
  deleted, and resumed when the row comes back.
- **How to turn it on:** *Device › Sensors › Keep templates in sync* (admin), one row per template of the device that
  has tables. **Preview and turn on** shows what the first sync would add and pause; nothing is written until you turn
  it on, and a row you untick is never added. While it is on: **Sync now**, **Turn off**, the last result, and the
  new sensors with **Mark as seen**.
- **When it runs:** every 60 minutes (`template_sync_interval_min`, 10–10 080); at most 32 new sensors per sync
  (`template_sync_max_new`, 0 = no limit; the rest wait for the next sync); one event per sync that changed at least
  `template_sync_event_min` sensors (default 1); none for the first sync, which you previewed; never one per sensor.
  Every automatic change is audited.
- **Safe by design:** a sensor you deleted is never added again; a table that fails, times out, answers no rows or is
  read only in part marks nothing as gone; a row that is still there but that the template does not select now
  (zero, filtered, past its maximum) is never paused and never added. The device is only read (SNMP).
- **Infrastructure bindings:** an instance set that syncs shows "N new, N missing" and when it syncs next on the
  binding card.
- **Limits:** the template's SNMP table entries only. Turning it off stops syncing; nothing is deleted or resumed.
- **Default:** OFF for every device (no feature toggle): the device is exactly as before until an admin turns it on.
  Migration `0049_template_sync`.

<!-- infra: ש9 -->
## Shared credential accounts (no toggle of its own)

Detail: [api.md "[idea-S9] Shared credential accounts"](api.md#idea-s9-shared-credential-accounts),
[connection-profiles.md](connection-profiles.md).

- **What it does:** one login (username and password) that several connection profiles of the kinds WinRM, LDAP,
  PowerShell (Exchange) and SQL Server sign in with. Change the password once in *Settings › Connection profiles ›
  Shared accounts*, and every profile that uses the account follows at once (each profile change is audited with
  secrets masked, and its sign-in back-off is cleared).
- **How to use it:** in a WinRM, LDAP, PowerShell or SQL Server profile, **Sign in with** a shared account (the
  username and password fields are then hidden) or the profile's own login.
- **Only the login is shared:** authentication method, transport, port, TLS trust, realm / KDC, LDAP hosts and the
  SQL Server instance stay per profile, and each profile keeps its own Test.
- **Limits:** password logins only (not a certificate, a service identity or LDAP's login-settings source). An
  account a profile uses cannot be deleted (move its profiles first). The password is never shown, logged, or put
  in an event, an export or an error; `netmon secrets rekey` re-encrypts it. Admin only.
- **Where it shows:** the *Shared accounts* card is shown while the servers or applications area is ON (the areas
  whose profiles can use an account), or while accounts exist; it names only the protocols of the areas that are ON.
  Adding or editing an account needs an infrastructure area ON; reading and deleting do not.
- **Default:** no accounts; every profile keeps its own login and is stored and answered exactly as before.
  Migration `0047_credential_accounts`.

<!-- infra: ש6 -->
## Ask the assistant about the AWS inventory and the infrastructure (no toggle of its own)

Detail: [api.md § [3b] Tools](api.md) (rows tagged idea-S6).

- **What it does:** four new read-only assistant tools. They read only what NetworkMonitor stores; nothing is asked
  of AWS or of a monitored system:
  - **AWS resources** by type, VPC (id or name), name, account, region, or added since a time: "which instances were
    added to this VPC this week?" (with the AWS inventory).
  - **AWS changes** (created, updated, deleted) in a range of at most 31 days: the names of the changed fields only,
    never their values (with the AWS inventory).
  - **VMs and ESXi hosts** by name, power state or condition, with IP, guest OS, host and source (with
    virtualization).
  - **A device's infrastructure status:** its templates and what changed since a time, the collection state per
    source, the Windows OS and privilege check; with the timeline, "what changed on this server since yesterday?"
    (with any infrastructure area).
- **How to turn it on:** no switch of its own. Each tool is offered only while the assistant and the tool's own
  feature are ON.
- **Limits:** limits are settings (defaults: 100 resources, 200 changes over at most 31 days, 100 VMs/hosts); a
  larger limit asked by the model is cut to the setting and marked truncated; removed VMs are never listed; names written by others (AWS
  tags, monitored systems) are treated as data, not instructions; no secret in any answer. The existing tools and
  their order are unchanged. No migration.

## Monitoring keeps running when the database holds a lock (protection, ON)

A check whose result could not be written because another database transaction held a lock (for example a
transaction left open, or a large delete that hung) used to wait without end. The sensor then stopped being checked,
and the only sign was an old *Last check* time. Detail: [architecture.md § 20](architecture.md#poll-robustness-1-10),
[api.md](api.md#poll-robustness-1-10), [data-model.md](data-model.md#poll-robustness-settings). No migration.

- **A blocked write now gives up** after 5 seconds of waiting for a lock (setting `poll_write_lock_timeout_ms`) or
  30 seconds per statement (`poll_write_statement_timeout_s`). Nothing of that one check is stored, a warning is
  logged with the sensor and the setting, the event is counted, and the sensor runs again at its next time. *Run
  check now* answers "The check ran, but its result could not be saved because the sensor is locked by another
  database change. Try again shortly." Turn the protection off with `poll_write_timeouts_enabled` (the write then
  waits as before).
- **A check that does not finish** (running longer than its timeout plus 60 seconds, `poll_stuck_margin_s`) is
  logged once as a warning, with one more line when it ends. Admins see such checks, and results not saved in the
  last 5 minutes, in the monitoring-load banner. Turn this off with `poll_stuck_watch_enabled`.
- **"Stuck" sensors.** A sensor that has not been checked for 3 of its intervals (`sensor_stuck_intervals`; 0 turns
  it off) shows a clock symbol and the word **Stuck** next to its status, in the sensor list and on the sensor page.
  Its status itself does not change, and it is not an alert. Paused sensors, sensors of disabled devices and sensors
  that have not run yet are never shown as stuck. The API adds `stuck: true` and `stuck_since` to such a sensor only.
- **A lost result is shown.** When a check's result could not be saved, the event log gets one entry, for example
  "The result of a check of Ping on core-sw could not be saved: the database was busy (lock wait over 5000 ms). The
  sensor will run again at its next time." (at most one per sensor per hour; it is not an alert), and the sensor's
  page shows **Last result not saved** until the next result is saved.

With the defaults, nothing changes on a healthy system.

## New versions (setting `update_check_enabled`, OFF by default)

Detail: [architecture.md § 20](architecture.md#update-check), [api.md](api.md#update-check),
[data-model.md](data-model.md#update-check). No migration.

- **What it does:** *Settings → General → New versions* can tell administrators when a newer NetworkMonitor version is
  published. Administrators then see "Version X is available" at the top of the screen, with what changed, whether
  the release includes a security fix, and a link to the release notes. Nothing is installed or downloaded.
  "Dismiss" hides the notice for that version only (saved in the account); a later version shows it again. Viewers
  never see it.
- **Off means silent:** while the switch is off, the server sends nothing anywhere to learn about versions.
- **When on:** the server reads the latest release once a day (`update_check_interval_h`, 24–720 hours) through the
  same proxy, certificate and outbound-address rules as the other outbound connections. The request carries nothing
  about the installation: no version, no server name, no identifier. The versions are compared on the server.
- **A check that fails stays quiet:** the settings card shows the reason in plain language (name not resolved,
  certificate not trusted, proxy, timeout, HTTP status, not a release document). No event, alert or notification is
  written. For a network without Internet access, set the release address (`update_check_url`) to an internal https
  mirror of the same document.

## Config backup

- **New driver, Lenovo ENOS** (unverified; ThinkSystem / RackSwitch NE- and G-series): `enable`, the session-only `terminal-length 0`, `show running-config` (show only), matched by the template `lenovo_enos` or the exact sysObjectID `1.3.6.1.4.1.19046.1.18.27`; needs an account that can enter Privileged EXEC.

## Fixes found during the release

- **Flows, AWS conversations:** the conversation key now includes the exporter, so two VPCs with the same interface
  index and the same 5-tuple no longer collapse into one row (a stale row could stay on screen after a new filter).
  Also on the records basis.
- **S3 hourly layout right after midnight UTC:** *Discover* listed only today's UTC folder, which is still empty in
  the first minutes after midnight, so an hourly layout was not detected until the next discovery. It now lists
  today's folder, then yesterday's.
- **AWS keep-alive retry:** an AWS endpoint, proxy or NAT can close an idle connection just as NetworkMonitor reuses
  it from its pool; the request then failed before it reached AWS, and an occasional poll ended as a network error.
  Such a read is now sent once more on a new connection, signed again — for VPC Flow Logs and for the AWS inventory
  and its identity / role calls (STS), the account Test included. Only once per call, only when no answer started,
  and never for anything but a read.
- **Shared accounts card:** shown only while an area that can use it (servers or applications) is ON, or while
  accounts exist, and it names only the protocols of the areas that are ON (it was shown, naming WinRM, with only
  virtualization ON).
- Flow records: a background CSV export that finishes while you are on the Flows page now shows its finish message
  with *Download*; autocomplete names are never cut (the id and detail are); the record store's size is measured
  right after the first stored batch.
- **From the run against a real AWS account:** AWS answers sent gzip-encoded are decoded (the page-size limit
  applies to the decoded size too); requests vs replies counts a conversation logged at both ends once, and the red
  window names the answered count; the *Discover flow logs* dialog shows long bucket names readably with *Use* in view.
- **The assistant:** every placeholder form in an answer shows the real address again; a flow scope whose switch is
  OFF is not offered; flow answers say how far back the records go, naming the earliest record actually stored;
  "what changed on this server" states the collection status (collecting, stale, failing, not collected); tool steps
  show a readable label, never the raw tool id.
- **Find and the server page:** an IP finds a device monitored by name (above); the top-bar search finds a device by
  name; the Windows server's event-log tab is named *Windows event log*. A shared account being edited keeps what you
  typed right after opening it. A template sync the device did not answer is a failed sync, not "0 added, 0 gone".
- **Template sync follows renumbered rows:** a table row is now identified by its name (for a UniFi access point the
  SSID with its radio band, e.g. "HomeWiFi (na)"), not by its SNMP index. When a new SSID appears in the middle of
  the table and the rows after it get new indexes, each sensor stays with its network (it is re-pointed to the new
  index in NetworkMonitor's database; nothing is written to the device), only the new SSID is added, and the sync's
  one event names the re-pointed sensors. Before, the existing sensors showed another SSID's clients and a duplicate
  sensor was added. A row whose name is missing or shared by several rows keeps the index as before. After the
  upgrade the first sync maps the stored rows (and the rows you excluded) to their names, without adding or pausing
  anything. Without keep-in-sync, sensors still read their index (found in a simulator; how a real U7 numbers its
  rows is not known).
- **Apply template again after a new SSID appeared in the middle:** pressing *Apply template* again before any sync
  ran matched the rows by index, so a duplicate sensor was created, four sensors showed another network's clients,
  and the sync that ran afterwards still said everything was fine. The apply now uses the same rule as the sync:
  each sensor stays with its network by name (it is re-pointed, keeping its history), the new network gets its own
  sensor, and nothing is duplicated. A device that already has such a duplicate is repaired by the next *Apply
  template*: the older sensor (with the history) is kept and re-pointed, and the newer duplicate is removed if
  nobody changed it; if someone did, it is kept and the result says so. Until then, a sync that cannot move a
  sensor to its row says so on the device page instead of "0 added, 0 gone". Tested with a simulator.
- **Apply template again after an SSID was deleted:** when a network was removed on the access point (for example
  Guest, with IoT moving up into its place) and *Apply template* was pressed again with keep-in-sync off, the deleted
  network's sensors kept their place and showed the next network's numbers, while that network's own sensors stayed
  behind with no data and the result said they could not be moved. Turning keep-in-sync on afterwards did not see
  the deletion either, and the device page suggested applying the template again, which did not help. Now the apply,
  and a sync turned on after the deletion, recognize a network that is gone by the name its sensors were created
  with: its sensors are paused as "No longer present on the device" (not deleted, their history stays), and the
  other sensors move to their networks. The same when a network is replaced by another one, or renamed, at the
  same place in the table: before, its sensors showed the new network's numbers, the new network got no sensor,
  and a sync turned on afterwards said "0 added, 0 gone"; now the old sensors are paused and the new network gets
  its own sensors (a renamed network therefore starts new sensors; the paused ones keep the old history and can be
  deleted). If the network comes back, its sensors follow it and resume. A sensor you
  paused yourself stays paused. When the device does not answer, or the table could not be read in full, nothing is
  paused or moved. A row without a name, or with a name several rows share, keeps the old behaviour. The device page
  now says what to do when a sensor still cannot follow its row (apply the template again, which removes a duplicate
  nobody changed; otherwise delete the other sensor). Tested with a simulator.
- **Switch ports of a stacked switch with extra modules:** the front panel drew ports of different modules that
  share a port number in one place, so some ports were missing (e.g. two members with 48 × 1G and two 4 × 10G
  modules each: 104 of 112 ports drawn, 1/2/1–4 and 2/2/1–4 missing). Uplink ports of each module now get their
  own block, and every physical port is drawn exactly once; an ordinary switch looks as before. The port list,
  the interface list of *Add sensor* and the port list of *Apply template* are now sorted by port name
  (member / module / port: 1/1/2 before 1/1/10, 1/1/48 before 1/2/1), not by SNMP index.
- **An interface sensor stays with its port when the switch renumbers its interfaces:** a stacked switch
  can give its ports new SNMP indexes when a member or module is added or after a reboot. An interface sensor
  read only its stored index, so it then showed another port's traffic under its own name, and the port that
  took over an old sensor's index was shown as "already monitored" in *Add sensor* and *Apply template* and
  could not be added. The sensor now also checks the port's name at every poll; when the name moved to another
  index (and only one port has it) the sensor follows it — same sensor and history, our database only, the
  counters start again so there is no false spike — and the pickers mark only the port a sensor really
  follows. A sensor without a stored name, or whose name is missing or shared by several ports, reads its
  index as before. (Found and tested with a simulated stack.)
- **What you set on a port stays with the port when the switch renumbers its interfaces:** the connected
  equipment you chose for a port, the port's importance (important / not important), a topology link drawn to
  it and its flapping state and history were kept by SNMP index, so after a renumbering they appeared on the
  port that took over the index: another port was marked important (and got the alerts), the link showed on
  the wrong port, and a port that kept flapping started counting from zero while the flapping warning stayed on
  the old index. The next port inventory run now moves each of them with its port by name — only in our
  database, nothing is written to the switch — including ports that swap indexes. The port list's linked
  sensor, the importance mark and *Apply template* also find the port's own interface sensor before its next
  poll. A port without a name, or whose name is missing or shared by several ports, keeps its index as before;
  a port that was missing from the port list when the switch renumbered (e.g. a stack member that was down)
  also keeps its index. Nothing changes at the upgrade itself (no database change); a renumbering the port list
  already showed before the upgrade is not undone. (Found and tested with a simulated stack.)
- **Traffic on fast ports with 32-bit counters.** An interface sensor that has been reading the 64-bit
  counters no longer drops to the 32-bit counters when one 64-bit request is not answered: the request is
  retried once, then that poll fails and the next one carries on with the 64-bit counters. The counter width
  in use is kept in the sensor's state. A port that only has 32-bit counters (SNMP v1, or an agent without
  the 64-bit ones) and is fast enough for them to wrap more than once between polls (for example 10 Gbit/s)
  no longer shows a wrong traffic number: the traffic and utilization channels stay empty and the sensor's
  message says "32-bit counters wrap faster than the poll interval at this speed…; use SNMP v2c/v3". Slower
  ports are unchanged. (Tested with simulated agents.)

## Upgrade notes — what moves, no action needed
<a id="upgrade-notes"></a>

- **The assistant's AWS settings move automatically.** If the assistant was configured in 1.9 (access key, Roles
  Anywhere certificate and key, a pending CSR, or the default chain), the upgrade creates the connection "Default"
  from them and points the assistant at it. Region, model, Bedrock endpoints and every other assistant setting are
  unchanged, and the assistant keeps answering. The stored secrets move as they are (still encrypted with your
  `secret.key`; never decrypted, logged or shown). Nothing to do.
- **No assistant configured in 1.9:** no connection is created; add one under *Settings → AWS* when needed.
- **Where things are now:** *Settings → Assistant (AI) → AWS access* (in the Amazon Bedrock connection card) chooses the connection and the optional role hop;
  authentication, proxy and certificate are edited under *Settings → AWS*. The old `/api/assistant/cert*` endpoints
  are gone (use `/api/aws/connections/{id}/cert*`).
- **Rollback to 1.9.0:** the 1.9 authentication keys stay in the assistant settings (encrypted) and are kept in step
  while the assistant uses "Default" directly, so a container rollback to 1.9.0 keeps a working assistant. After you
  move the assistant to another connection or a role hop, a rollback finds the last mirrored state.
- **Key rotation:** `netmon secrets rekey` now also re-encrypts the AWS connection secrets and the shared credential
  accounts.
- **Endpoint changes need the secret again** (as in 1.9): changing a connection's endpoint override or proxy, or the
  assistant's Bedrock / Knowledge Base endpoint, asks for the stored secret in the same request. An uploaded
  certificate is confirmed by choosing its private key file (or pasting it): the server compares it with the stored
  key and never saves it, so the assistant can move onto a Roles Anywhere connection in one step, even while ON
  (Test, then Save, each with the key). Alternatively delete the certificate, save, upload again. A pending CSR (or
  a certificate issued for one, whose key never left the server): delete, save, generate a new CSR. The connection
  now remembers whether its certificate's key was uploaded or created for a CSR, so the prompt offers the key only
  when it can work (certificates stored before this change: offered, as the origin is unknown). With the server's
  default credential chain the change is allowed and audited.
- **VPC Flow Logs (part 2):** the upgrade adds the flow-log tables and new columns on `flow_exporters` (existing
  NetFlow / IPFIX / sFlow exporters become `kind = 'device'`; their data and every Flows view are unchanged). The
  feature is OFF: nothing calls AWS until you turn it on and add a source. Turning `flows` OFF does not affect flow
  logs, and the Flows page shows when either feature is ON.
- Migration `0043_aws_connections`; works on TimescaleDB and plain PostgreSQL. A test database made from the
  `phase4-0a` branch is refused (recreate it).
- **AWS inventory:** migrations `0044_aws_inventory` (four new tables) and `0046_aws_state_sensors` (the sensor type
  `aws_tgw_attachment`); both database modes, no existing data touched. The feature is **OFF** after the upgrade:
  nothing calls AWS and no screen changes until you turn it on and add an account.
- **Rollback:** the `0046` downgrade is refused while AWS transit gateway attachment sensors exist (delete them, or
  set `NETMON_FORCE_DOWNGRADE=1` to delete them with the downgrade). The `0044` downgrade is refused while AWS
  accounts are configured (delete them in Settings → AWS, or set `NETMON_FORCE_DOWNGRADE=1` to drop them).
- New settings (configurable ceilings) for the assistant's AWS inventory / infrastructure tools (admin,
  `PUT /api/settings`, 1–10 000 000): `assistant_infra_cloud_max` (100), `assistant_infra_changes_max` (200),
  `assistant_infra_changes_days` (31), `assistant_infra_objects_max` (100). The defaults are the values these tools
  already used, so nothing changes until an admin changes them.
- **Former fixed limits are now settings** (admin, `PUT /api/settings`; the default is the old value, so nothing
  changes): `aws_cert_expiring_days` (30, 1–365); the assistant's flow tools `assistant_flow_rows_max` (25),
  `assistant_flow_windows_max` (25), `assistant_flow_filter_errors_max` (10), `assistant_flow_candidates_max` (10),
  `assistant_flow_resolved_items_max` (20); the search `aws_flowlogs_filter_errors_max` (20),
  `aws_flowlogs_filter_candidates_max` (10), `aws_flowlogs_lookup_max` (100); `poll_write_failure_event_every_s`
  (3600); `update_check_notes_max_chars` (4000); the network timeouts `aws_http_connect_timeout_s` (10),
  `aws_http_timeout_s` (90), `aws_stream_first_event_timeout_s` (60), `aws_stream_idle_timeout_s` (30),
  `aws_metadata_timeout_s` (2), `update_check_timeout_s` (20), `update_check_connect_timeout_s` (10), for a server
  behind a slow proxy or VPC endpoint. Ranges and reasons: [data-model.md](data-model.md). A `limit` the assistant
  asks above its setting is cut to it and the answer is marked truncated (it used to be refused). Two silent cuts are
  gone: the filter in the export / exposure audit entries is stored whole (it was cut at 1000 characters), and the
  flow-log source form shows "+N more" past 50 chips.

### Migrations

Seven migrations, in this order; each works on TimescaleDB and plain PostgreSQL. `0046` to `0049` only add: no
existing row, column or setting is changed.

| Migration | What it adds |
|---|---|
| `0043_aws_connections` | the AWS connections; the assistant's 1.9 AWS settings become the connection "Default" (above) |
| `0044_aws_inventory` | four tables for the AWS inventory |
| `0045_aws_flow_logs` | the flow-log tables and new columns on `flow_exporters` (existing exporters become `kind = 'device'`) |
| `0046_aws_state_sensors` | the sensor type `aws_tgw_attachment` (the list of allowed sensor types gains it) |
| `0047_credential_accounts` | the table `credential_accounts` (shared credential accounts); profiles are not touched |
| `0048_aws_flow_records` | the empty record table `aws_flow_records` and the column `aws_flowlog_sources.raw_store` (`false` for every source); at the next start the empty table becomes a hypertable (TimescaleDB) or a table partitioned by day (plain PostgreSQL) |
| `0049_template_sync` | the table `device_template_sync` (a device template kept in sync); no row until an admin turns sync on |

### New features, settings and their defaults

| Feature / setting | Default | What it does |
|---|---|---|
| feature `aws_flow_logs` | OFF | VPC Flow Logs, their search, and the assistant's AWS flow tools |
| feature `aws_inventory` | OFF | the AWS inventory and cloud map, the transit gateway attachment sensor |
| *Store records for search* (`raw_store`, per flow-log source) | OFF | keeps a source's records for search |
| `aws_flowlogs_raw_retention_hours` | 72 | how long stored records are kept |
| `aws_flowlogs_raw_max_records_day` | 0 (unlimited) | records one source may store per UTC day |
| `aws_flowlogs_raw_compress_after_hours` | 6 | TimescaleDB only: compress older records |
| `aws_flowlogs_search_timeout_ms` / `aws_flowlogs_search_concurrency` | 15 000 / 4 | the search's time limit and searches at once |
| `aws_flowlogs_rr_red_ratio_pct` / `aws_flowlogs_rr_min_requests` | 80 / 10 | when a requests-vs-replies window is red |
| `aws_flowlogs_export_direct_max_rows` / `aws_flowlogs_export_max_rows` | 100 000 / 10 000 000 | rows of a direct / background CSV |
| `flows_exposure_enabled` | `false` | the Internet exposure tab |
| `aws_flowlogs_exposure_sensitive_ports` / `aws_flowlogs_exposure_top_sources` | 18 ports / 5 | sensitive ports listed first; public sources per row |
| `flows_device_search_enabled` | `false` | the search for on-prem flows |
| `update_check_enabled` | `false` | the new-version check |
| `update_check_interval_h` / `update_check_url` | 24 / the project's public release | how often and where the check reads |
| `poll_write_timeouts_enabled` | **`true`** | a check's result write gives up on a lock |
| `poll_write_lock_timeout_ms` / `poll_write_statement_timeout_s` | 5000 / 30 | its two limits |
| `poll_stuck_watch_enabled` / `poll_stuck_margin_s` | `true` / 60 | log and list checks that do not finish |
| `sensor_stuck_intervals` | 3 (0 = off) | the **Stuck** marker on a sensor not checked for that many intervals |
| *Keep templates in sync* (per device and template) | OFF | adds and pauses template sensors as table rows come and go |
| `template_sync_interval_min` / `template_sync_max_new` / `template_sync_event_min` | 60 / 32 / 1 | how often it syncs, new sensors per sync, changes before an event |

The other search limits (filter length, terms, nesting, autocomplete, chart points) and every limit of VPC Flow Logs
and the AWS inventory are settings too; see [data-model.md](data-model.md#aws-flow-search-1-10). Find across the
system, Connection health, the shared credential accounts and the assistant's inventory and infrastructure tools have
no switch of their own: they follow the infrastructure areas and the AWS inventory (below). The tools' limits are
settings (*Upgrade notes*, above).

### What changes for you after the upgrade

**With every new feature at its default (OFF), the existing screens, APIs and behaviour are unchanged.** Nothing calls
AWS, no record is stored, no version check is made, and the Flows page and its API are exactly as in 1.9.

- **The one protection ON by default is the poll write timeout** (`poll_write_timeouts_enabled`): a check's result
  write that waits more than 5 seconds for a database lock (or 30 seconds per statement) gives up instead of waiting
  without end. That one result is not saved: a warning is logged, the event log gets one entry, the sensor page
  shows **Last result not saved**, and the sensor runs again at its next time. Before 1.10 the write waited, and the
  sensor stopped being checked. On a healthy system it never triggers. Turn it off with `poll_write_timeouts_enabled`.
- Two signals that come with it are also ON, and show only when something is wrong: a check that does not finish is
  logged and listed in the admins' monitoring-load banner (`poll_stuck_watch_enabled`), and a sensor not checked for
  3 of its intervals shows **Stuck** next to its unchanged status (`sensor_stuck_intervals`; 0 turns it off).
- **Always on, additive:** the cause and "what to check" next to a connection failure (status texts, alerts,
  notifications, webhooks, events, exports and reports unchanged), and the help buttons (i).
- **If an infrastructure area or the AWS inventory is already ON:** *Find* shows "Across the system", the
  *Connection health* page and menu entry appear, *Settings › Connection profiles* shows the *Shared accounts* card
  (servers or applications area), and, with the assistant ON, it gains the read-only inventory and infrastructure
  tools. None of them changes stored data; profiles keep their own login until you choose an account.

### Rollback (downgrade)

A pre-deploy database backup is taken automatically; the database is never rolled back automatically. A downgrade
never deletes configuration silently: each step below is refused while it would delete something, unless
`NETMON_FORCE_DOWNGRADE=1`.

- `0049_template_sync`: refused while a device template is kept in sync. With the override the table is dropped;
  sensors keep working, a sensor the sync paused stays paused (resume or delete it by hand), and the "new" mark is
  no longer shown.
- `0048_aws_flow_records`: refused while a source stores records or the record store is not empty. Turn record
  storage off in *Settings → AWS* and wait for the retention, or set the override, which deletes the stored records.
  The per-minute summaries are not touched.
- `0047_credential_accounts`: refused while shared accounts exist. With the override the accounts are dropped;
  profiles that used one keep the login they were given last, so they keep working.
- `0046`, `0045`, `0044` and `0043`: as above.

## Also in this release

- The 1.9.1 fixes (Kerberos with SSO in the same realm; the Exchange service name).
- Operations: a completion message no longer appears over its own dialog, and an export file shows when it
  expires.
- **Help buttons (i)** next to the fields of every form, always on, in English and Hebrew.
- VPC Flow Logs: when S3 objects cannot be read, the source health says why (`failed_objects:<code>`); every AWS
  *Test* step now shows the real network cause (untrusted certificate of a TLS-inspecting proxy, proxy refusal, DNS,
  timeout) with hints, e.g. add the corporate root CA to `deploy/certs`.
- Dependencies: a status change that arrives during the first load no longer triggers a second, unneeded load.
- Migrations `0043_aws_connections`, `0044_aws_inventory`, `0045_aws_flow_logs`, `0046_aws_state_sensors`,
  `0047_credential_accounts`, `0048_aws_flow_records`, `0049_template_sync`. A pre-deploy database backup is
  taken automatically; the database is never rolled back automatically.

## Known issues

- **Tested against a real AWS account, in part:** on 26–27 December the release ran against a real AWS account in
  one region (eu-north-1): VPC Flow Logs search, requests vs replies, internet exposure, the AWS inventory and cloud
  map, and the assistant through Amazon Bedrock. The findings of those runs are fixed in this release (see *Fixes found
  during the release*). Not yet run against a real account: IAM Roles Anywhere, a CloudWatch Logs flow-log source, and
  more than one AWS account; those were verified against an AWS simulation that checks request signing. Behind a
  TLS-inspecting proxy, add the corporate root CA to `deploy/certs`. Run *Test* on the connection, the flow-log source
  and the inventory account after the upgrade.
- **Lenovo ENOS driver:** verified against a simulation only, not yet against a real switch.
- **Search for on-prem flows:** tested with a simulated NetFlow exporter only, not yet with a real device.

---

## בקצרה (עברית)

> שוחררה ב-30 בדצמבר 2026.

**חדש:** חיבורי AWS משותפים בהגדרות › AWS (העוזר עובר אליהם אוטומטית, בלי שום פעולה); VPC Flow Logs מ-S3 או
CloudWatch, עם **חיפוש** ברשומות, בקשות מול תשובות ותצוגת **חשיפה לאינטרנט**; **מלאי AWS ומפת ענן**: חשבונות, VPC,
רשתות, gateways, ממשקים ומכונות, רשימת משאבים, שינויים בין סריקות וחיישן חדש למצב transit gateway attachment;
**חיפוש בזרימות מקומיות** (NetFlow, IPFIX, sFlow); העוזר יכול לחפש בתעבורה, במלאי AWS ובתשתית, לקריאה בלבד; **בדיקת
גרסאות חדשות**. כל אלה כבויים כברירת מחדל. כשל חיבור מוצג עכשיו עם **הסיבה** ועם **מה לבדוק**. הניטור ממשיך לרוץ גם
כשמסד הנתונים מחזיק נעילה (הגנה פעילה כברירת מחדל). לתחומי התשתית: חיפוש בכל המערכת, דף בריאות החיבורים, סנכרון
תבניות להתקן וחשבונות התחברות משותפים. כפתורי עזרה (i) ליד השדות בכל הטפסים, תמיד דלוקים. גיבוי קונפיג למתגי
Lenovo ENOS (לא אומת מול מתג אמיתי).
החיפוש בזרימות מקומיות נבדק מול סימולטור בלבד, ועדיין לא מול ציוד אמיתי.
המערכת רק קוראת מ-AWS ולעולם לא משנה בו דבר. ב-26 וב-27 בדצמבר הגרסה נבדקה מול חשבון AWS אמיתי
באזור אחד (eu-north-1): חיפוש ביומני הזרימה, בקשות מול תשובות, חשיפה לאינטרנט, מלאי AWS ומפת הענן, והעוזר דרך Amazon
Bedrock, והממצאים תוקנו בגרסה. עדיין לא נבדקו מול חשבון אמיתי: IAM Roles Anywhere, מקור יומני זרימה מ-CloudWatch Logs,
ויותר מחשבון AWS אחד (אלה נבדקו מול סימולציה). מאחורי פרוקסי שבודק HTTPS יש להוסיף את תעודת ה-CA הארגונית ל-`deploy/certs`.
כולל את תיקוני 1.9.1, ובנוסף: הודעת סיום לא מופיעה יותר מעל החלון שלה, וקובץ ייצוא מציג מתי יפוג.
שבע מיגרציות למסד הנתונים (0043 עד 0049; מ-0046 עד 0049 הן רק מוסיפות); גיבוי נלקח אוטומטית לפני הפריסה.

## חיפוש ביומני הזרימה של VPC (התכונה `aws_flow_logs` כבויה כברירת מחדל; שמירת רשומות כבויה כברירת מחדל בכל מקור)

מחפשים ביומני הזרימה בתוך NetworkMonitor לפי שמות, IP, פורט וכיוון: בלי שאילתות CloudWatch, בלי לחפש מזהי ENI ובלי
עלות לכל סריקה. כל חיפוש רץ על מסד הנתונים של NetworkMonitor; דבר אינו נשלח ל-AWS.

- **שמירת רשומות לכל מקור.** ב*הגדרות ← AWS ← יומני זרימה של VPC* אפשר לשמור כל רשומה כפי ש-AWS כתב אותה
  (*שמירת רשומות לחיפוש*, כבוי כברירת מחדל). **בדיקת** המקור מעריכה את הנפח לפני ההפעלה (רשומות ביום והנפח בזמן
  השמירה). כרטיס המקור מציג כמה רשומות נשמרו היום, כמה מקום הן תופסות ואזהרה כשהתקציב היומי נוצל. הגדרות, כל אחת עם
  הסיבה שלה: זמן שמירה (72 שעות), תקציב רשומות יומי לכל מקור (ללא הגבלה), דחיסה אחרי (6 שעות, TimescaleDB בלבד:
  קטן פי 8–15). הסיכומים לפי דקה ממשיכים לעבוד בדיוק כמו קודם, בכל תקציב.
- **שורת חיפוש אחת** מעל דף התעבורה (תחום AWS) שחלה על כל הדף: הגרף, המדברים המובילים, היישומים, השיחות, הפילוח
  ו**טבלת הרשומות** החדשה (שורה לכל רשומת AWS; ליד כתובת מופיע שם המכונה כשהוא ידוע: `10.0.1.10 (web-1)`). בונים
  סינון בבחירת שדה והקלדה (השלמה אוטומטית מהמלאי: `web` ← web-1, web-2, Subnet web-a), בלחיצה על ערך בטבלה (Alt+לחיצה
  מחריגה אותו), או בהקלדת ביטוי עם AND, OR, NOT וסוגריים — שגיאה מסומנת בדיוק במקומה.
- **שמירה ושיתוף:** סינונים נשמרים בשם; הסינון נמצא בכתובת הדף (שולחים קישור, והעמית רואה אותו דבר); ייצוא ל-CSV
  (ישיר, או ברקע לתוצאות גדולות).
- **בקשות מול תשובות.** כשהסינון מצטמצם לפורט אחד או לשיחה אחת, גרף מציג בקשות ותשובות לאורך הזמן; חלון עם בקשות
  וללא תשובות, או עם הרבה פחות תשובות, מסומן באדום: „התקבלו 900 מנות, נשלחו 560 תשובות (62%)”. לחיצה פותחת את
  הרשומות של אותן דקות. כשבפורמט יש דגלי TCP מוצגים גם ניסיונות התחברות (SYN) ללא SYN-ACK. סף האדום הוא הגדרה (80%).
- **מגבלות גלויות בדף:** AWS סופר מנות בחלונות של דקה או 10 דקות (לא מנות בודדות; מומלץ חלון של דקה); אין תוכן; צד
  הענן בלבד; AWS מוסר באיחור של כמה דקות; חלונות NODATA / SKIPDATA מוצגים כנתונים חסרים; לפני זמן השמירה אפשר לסנן
  רק לפי חשבון, אזור, VPC, תת-רשת, ENI, מקור ו-ACCEPT / REJECT (מהסיכומים), והדף מסמן את הגבול; שמות דורשים את מלאי AWS.
- **שדרוג:** המיגרציה `0048_aws_flow_records` מוסיפה את טבלת הרשומות (ריקה) ואת המתג לכל מקור (כבוי). דבר אינו משתנה
  עד שמפעילים שמירה במקור.

## חשיפה לאינטרנט (Flows › AWS; ההגדרה `flows_exposure_enabled` כבויה כברירת מחדל)

**דבר אינו משתנה עד שמפעילים.** הגדרה חדשה, **הצגת תצוגת החשיפה לאינטרנט** (`flows_exposure_enabled`, הגדרות › AWS ›
VPC Flow Logs › מגבלות, קבוצה „חשיפה לאינטרנט”), מוסיפה ל-Flows › AWS לשונית **חשיפה לאינטרנט**. היא דורשת שיומני
הזרימה של VPC יהיו פעילים ושלפחות למקור יומני זרימה אחד תהיה מופעלת **שמירת רשומות לחיפוש**; היא קוראת רק את
הרשומות השמורות (שום דבר לא נשאל מ-AWS).

- **לאילו ENI שלי מגיעות כתובות ציבוריות, ובאיזה פורט?** שורה לכל ENI, פרוטוקול ופורט יעד בטווח הזמן של הדף: היעד (שם
  המכונה וה-ENI), הפורט, כמה כתובות ציבוריות שונות ניסו, החלוקה בין ACCEPT ל-REJECT (מנות ובתים), הבתים, ומתי נראה
  לראשונה ולאחרונה.
- **פורטים רגישים תחילה** — גישה מרחוק (SSH,‏ RDP,‏ VNC,‏ WinRM,‏ Telnet), שיתוף קבצים של Windows, מסדי נתונים,
  מטמונים, מנועי חיפוש וממשק Docker — מסומנים בסימן ובמילה. הרשימה היא הגדרה (פורטים רגישים).
- **מי דפק בדלת:** כל שורה נפתחת למקורות הציבוריים המובילים שלה („ועוד 12”; כמה מוצגים — הגדרה, 5).
- **פתיחה בחיפוש** מכניסה את הסינון המדויק של השורה לסרגל החיפוש עם אותו טווח זמן, כך שטבלת הרשומות מציגה בדיוק את
  הרשומות שנספרו בשורה; **שמירת סינון** שומרת אותו בסינונים השמורים שלכם. **ייצוא ל-CSV** כמו בכל מקום (ישיר או
  ייצוא ברקע).
- „ציבורי” פירושו: לא טווח פרטי (10/8,‏ 172.16/12,‏ 192.168/16,‏ CGNAT 100.64/10, כתובות IPv6 מקומיות ייחודיות), לא
  link-local,‏ loopback,‏ multicast או כתובת לא מוגדרת, ולא בתוך **גושי ה-CIDR בעלי השם** שלכם (באותו כרטיס הגדרות).
- **מה היא לא יכולה לספר:** צד הענן בלבד; יומן זרימה מראה ניסיונות התחברות, לא אם שירות נוצל; שמות דורשים את מלאי
  AWS. תעבורה דרך מאזן עומסים עשויה להציג את כתובת המאזן.
- גם רשומות ש-AWS מסר באיחור נספרות: אלה ניסיונות התחברות אמיתיים.
- כשאף מקור אינו שומר רשומות, הלשונית אומרת זאת ומסבירה איך להפעיל את השמירה. כל עוד ההגדרה כבויה, הלשונית אינה
  מוצגת והדף וה-API שלו בדיוק כמו קודם.

## חיפוש בזרימות מקומיות (NetFlow, IPFIX, sFlow; ההגדרה `flows_device_search_enabled` כבויה כברירת מחדל)

**החיפוש בזרימות מקומיות כבוי כברירת מחדל; מפעילים אותו בהגדרות › תעבורה › „חיפוש בזרימות מקומיות”.** כל עוד הוא כבוי,
דף התעבורה וה-API שלו בדיוק כמו בגרסה 1.9. אחרי ההפעלה, תצוגת **מקומי** בדף התעבורה (NetFlow v5 / v9, IPFIX, sFlow)
מקבלת את אותו חיפוש כמו תצוגת AWS, על הנתונים ש-NetworkMonitor כבר שומר — דבר חדש אינו נשמר. מגבלות החיפוש (מגבלת זמן,
חיפושים בו-זמניים, גודל CSV) מופיעות באותה לשונית הגדרות › תעבורה כל עוד החיפוש פעיל.

- **שורת חיפוש אחת** מעל הדף: בוחרים שדה ומקלידים (השלמה אוטומטית מההתקנים והממשקים שלכם), לוחצים על ערך בטבלה
  (Alt+לחיצה מחריגה אותו), או מקלידים ביטוי עם AND, OR, NOT וסוגריים — שגיאה מסומנת בדיוק במקומה. שדות: IP או CIDR
  של מקור / יעד / כל צד, פורטים וטווחים, פרוטוקול, **מייצא** (שם התקן או כתובת המייצא) ו**ממשק כניסה / יציאה**
  (ifName, ifAlias או ifIndex). דוגמאות: `exporter = core-sw AND port = 443`,
  `out_if = Gi0/3 AND NOT ip = 10.0.0.0/8`, `dst_port IN (22, 3389)`.
- טבלת **שיחות לפי דקה** לתעבורה המתאימה, עם המייצא, הממשקים (כניסה ← יציאה), פורט השירות והנפח; ייצוא ל-CSV
  (ישיר, או ברקע לתוצאות גדולות).
- **שמירה ושיתוף:** סינונים נשמרים בשם (בנפרד מאלה של תצוגת AWS), הסינון וטווח הזמן נמצאים בכתובת הדף, וטווח זמן
  **מותאם** לצד הטווחים הקבועים.
- **מגבלות גלויות בדף:** זרימות מקומיות נשמרות כסיכומים — לכל מייצא ובכל דקה השיחות המובילות (ההגדרה
  `flow_top_conversations`, 500); זרימות קטנות יותר מצטרפות ל„אחר” וסינון לא ימצא אותן (הדף מציג כמה תעבורה זו). נשמר
  רק פורט השירות (לא של הלקוח), אין דגלי TCP, כיוון או accept / reject, והשיחות נשמרות `flow_raw_retention_hours`
  (24 שעות): לפני כן, הסיכומים בלי סינון עדיין מכסים את כל הטווח. בדגימה, הנפחים הם הערכה. אין תצוגת בקשות מול
  תשובות לזרימות מקומיות.
- **כשהחיפוש פעיל ואין סינון, הדף מציג את אותם מספרים כמו קודם**; בוררי המייצא והצד ולשונית הממשקים לא השתנו (חדש:
  שורת החיפוש, טווח מותאם וערכים לחיצים).

## שאלו את העוזר על התעבורה (בלי הגדרה משלו)

**דבר אינו משתנה כל עוד חיפוש התעבורה כבוי.** כשהעוזר פעיל ו**יומני הזרימה של VPC** (`aws_flow_logs`) או **החיפוש
בזרימות מקומיות** (`flows_device_search_enabled`) פעילים, העוזר יכול לקרוא גם את חיפוש התעבורה — לקריאה בלבד, באותה
שפת סינון, אותן מגבלות ואותן הרשאות כמו בדף התעבורה:

- **חיפוש בתעבורה:** „מי דיבר עם פורט 3343 בשעה האחרונה?”, „השיחות המובילות של
  `exporter = core-sw AND out_if = Gi0/3` היום” — סיכום קצר (המדברים, היישומים או השיחות המובילים והסכומים), אף פעם
  לא שפיכה של רשומות. העוזר מציין עד כמה אחורה יש רשומות, ובזרימות מקומיות — כמה תעבורה קטנה מכדי שיהיה אפשר לחפש בה.
- **בקשות מול תשובות** (AWS בלבד): „האם הבקשות לפורט 3343 נענות?” — החלונות האדומים בנוסח „התקבלו 900, נענו 560
  (62%)”, הדקות ש-AWS לא מסר כ**נתונים חסרים** (אף פעם לא כאפס תעבורה), ו-SYN ללא SYN-ACK כשהרשומות כוללות דגלי TCP.
  לזרימות מקומיות אין תצוגת בקשות מול תשובות, והעוזר אומר זאת.
- **הסבר סינון:** איפה ביטוי שגוי (המיקום המדויק), אילו שמות אינם חד-משמעיים ומה המועמדים, והאם בקשות מול תשובות
  זמינות עבורו.
- העוזר אינו רואה אף פעם bucket, prefix, log group, חיבור או מפתח — את מקור יומני הזרימה רק לפי שמו — ומתייחס לשמות
  מתגיות AWS ולשמות התקנים כנתונים ולא כהוראות. החיפושים שלו חולקים עם הדף את מגבלת הזמן ואת מגבלת „חיפושים בו-זמניים”
  (הגדרות › תעבורה / AWS).

## כשלי חיבור בשפה פשוטה

- כל כשל חיבור שהמוצר מציג — בדיקות (Test) של פרופילי חיבור, מצב איסוף התשתית, תוצאות בדיקת חיישן ודף החיישן, בדיקת
  LDAP, בדיקת SMTP, בדיקות ערוצי ההתראה ושלב ה-endpoint של Bedrock בעוזר — מציג עכשיו את **הסיבה** (תעודה לא מהימנה /
  שפג תוקפה / לשם אחר, TLS, פרוקסי, DNS, החיבור נדחה, זמן קצוב, היעד לא זמין) ואת **מה לבדוק**, באנגלית ובעברית.
  לתעודה לא מהימנה (CA ארגוני או חתום עצמית) הרמז מפנה ל-`deploy/certs` או ל-`NETMON_EXTRA_CA_FILE`, ואחר כך הפעלה מחדש.
- בחיישן, הסיבה והרמזים מופיעים בדף החיישן (וב-*Test* / *הרצת בדיקה עכשיו*) כל עוד החיישן אינו תקין; רשימות החיישנים
  ולוחות המחוונים לא השתנו.
- **טקסטי הסטטוס של החיישנים לא השתנו**, ולכן התראות, הודעות, webhooks, אירועים, ייצואים ודוחות נקראים בדיוק כמו קודם.
  ב-API נוספו שדות בלבד (`cause` / `hints`).
- תמיד פעיל (בלי הגדרה): הוא רק מוסיף את הסיבה ואת הרמזים ליד כשל שכבר מוצג.

<!-- infra: ש2 -->
## חיפוש בכל המערכת (בלי מתג משלו)

- **מה זה עושה:** דף *חיפוש* מחפש עכשיו גם בכל המערכת לפי כתובת IP או שם: התקנים (עם סימון לשרתי Windows), מכונות
  וירטואליות ושרתי ESXi של vCenter, ומלאי AWS, ולכל תוצאה קישור (דף ההתקן, רשימת המכונות הווירטואליות, או חלונית
  המשאב במפת הענן). הוא קורא רק את מה ש-NetworkMonitor כבר שומר; שום דבר לא נשאל ממערכת מנוטרת או מ-AWS.
- **איך מפעילים:** אין מתג משלו. „בכל המערכת” מופיע מתחת לשורת החיפוש כל עוד תחום תשתית כלשהו או מלאי AWS פעילים.
  כל חלק תלוי בתכונה שלו: מכונות וירטואליות ושרתי ESXi עם וירטואליזציה, סימון שרת Windows עם שרתים, AWS עם מלאי AWS.
- **איך הוא מתאים:** כתובת IP — התאמה מדויקת; שם — חלק מהשם, בלי הבדל בין אותיות גדולות לקטנות (2 תווים לפחות). שם
  שאינו כתובת MAC מחפש במערכת; כתובת IP מחפשת גם בטבלאות הפורטים וגם במערכת.
- **התקן שמנוטר לפי שם** (הכתובת שלו היא שם DNS) נמצא לפי IP דרך הכתובת שבדיקת ה-ping שלו פתרה בפעם האחרונה, בלי
  שאילתות DNS נוספות. לכן צריך לו חיישן ping ובדיקת ping אחת אחרי השדרוג (או אחרי שינוי הכתובת); כש-IP לא מוצא דבר,
  הדף מסביר זאת.
- **מגבלות:** מכונות וירטואליות שהוסרו, משאבי AWS שנמחקו, ו-ENI לפי שם אינם מוצגים (ENI נמצא לפי הכתובת שלו); כל חלק
  מציג עד `infra_view_max_rows` תוצאות ואומר כשהוא מציג רק את הראשונות.
- כשכל תחומי התשתית ומלאי AWS כבויים, דף *חיפוש* בדיוק כמו קודם (MAC / IP בטבלאות הפורטים). בלי מיגרציה.

<!-- infra: ש4 -->
## בריאות החיבורים (בלי מתג משלו)

- **מה זה עושה:** דף חדש, *בריאות החיבורים* (בתפריט), מציג במקום אחד את מצב כל חיבור ש-NetworkMonitor מחזיק החוצה:
  חיבורי AWS (ה-Test האחרון, קוד השגיאה, תוקף תעודת Roles Anywhere), חשבונות מלאי AWS (הרענון האחרון), איסוף
  התשתית לכל התקן ומקור (מצב, הצלחה וניסיון אחרונים, שגיאה, התחברויות שנכשלו, פרופיל החיבור שבשימוש או „ידני”) ופרטי
  התחברות מושהים, עם סיכום: תקין, נכשל, מושהה, כבוי, לא נבדק.
- **קריאה בלבד:** בנוי ממה שכבר שמור; שום דבר לא נבדק ולא נשאל ממערכת מנוטרת מהדף הזה (לכל כרטיס נשאר Test משלו).
  אין סוד באף שדה; מ-AWS רק קודי שגיאה.
- **איך מפעילים:** אין מתג משלו. הדף והכניסה שלו בתפריט קיימים כל עוד תחום תשתית כלשהו או מלאי AWS פעילים. חשבונות
  המלאי מוצגים עם מלאי AWS; שורות התשתית ופרטי ההתחברות המושהים — עם תחום תשתית.
- **מגבלות:** NetworkMonitor אינו יודע מתי פג תוקף של סיסמה: הדף מציג „לא ידוע”. תעודה מסומנת כעומדת לפוג 30 יום
  לפני שתוקפה פג (`aws_cert_expiring_days`, ברירת מחדל 30).
- כשכל תחומי התשתית ומלאי AWS כבויים, הדף והכניסה שלו בתפריט אינם קיימים; התפריט, הנתיבים וה-API בדיוק כמו קודם.
  בלי מיגרציה.

<!-- infra: ש5 -->
## סנכרון תבניות להתקן (לכל התקן, כבוי כברירת מחדל)

- **מה זה עושה:** אחרי שהוחלה תבנית על התקן, דיסקים, ספקי כוח, מאווררים, טמפרטורות ושורות טבלה אחרות שמופיעים מאוחר
  יותר מקבלים חיישנים, בדיוק כמו שהתבנית יוצרת אותם, עם הסימון **חדש**. שורות שנעלמו כבר לא נשארות חיישנים תקועים
  ב-Down: החיישנים שלהן מושהים עם „No longer present on the device”, לעולם לא נמחקים, וחוזרים לפעול כשהשורה חוזרת.
- **איך מפעילים:** *התקן › חיישנים › סנכרון תבניות* (מנהלים), שורה לכל תבנית של ההתקן שיש בה טבלאות. **תצוגה מקדימה
  והפעלה** מציגה מה הסנכרון הראשון יוסיף וישהה; שום דבר לא נכתב עד שמפעילים, ושורה שמבטלים את הסימון שלה לא תתווסף
  לעולם. כשהוא פעיל: **סנכרון עכשיו**, **כיבוי**, התוצאה האחרונה, והחיישנים החדשים עם **סימון כנצפה**.
- **מתי הוא רץ:** כל 60 דקות (`template_sync_interval_min`, 10–10 080); עד 32 חיישנים חדשים בכל סנכרון
  (`template_sync_max_new`, 0 = בלי הגבלה; השאר ממתינים לסנכרון הבא); אירוע אחד לכל סנכרון ששינה לפחות
  `template_sync_event_min` חיישנים (ברירת מחדל 1); בלי אירוע לסנכרון הראשון, שאותו ראיתם בתצוגה המקדימה; לעולם לא
  אירוע לכל חיישן. כל שינוי אוטומטי נרשם ביומן הביקורת.
- **בטוח מעצם התכנון:** חיישן שמחקתם לא יתווסף שוב לעולם; טבלה שנכשלה, שעבר הזמן הקצוב שלה, שלא החזירה שורות או
  שנקראה רק בחלקה לא מסמנת שום דבר כנעלם; שורה שעדיין קיימת אבל התבנית לא בוחרת אותה עכשיו (אפס, מסוננת, מעבר
  למקסימום) לעולם לא מושהית ולא מתווספת. מההתקן רק קוראים (SNMP).
- **קישורי תשתית:** קבוצת מופעים שמסתנכרנת מציגה בכרטיס הקישור „N חדשים, N חסרים” ומתי הסנכרון הבא.
- **מגבלות:** רק רשומות טבלת ה-SNMP של התבנית. כיבוי עוצר את הסנכרון; שום דבר לא נמחק ולא חוזר לפעול.
- **ברירת מחדל:** כבוי בכל התקן (בלי מתג תכונה): ההתקן בדיוק כמו קודם עד שמנהל מפעיל. מיגרציה `0049_template_sync`.

<!-- infra: ש9 -->
## חשבונות התחברות משותפים (בלי מתג משלהם)

- **מה זה עושה:** התחברות אחת (שם משתמש וסיסמה) שכמה פרופילי חיבור מסוג WinRM,‏ LDAP,‏ PowerShell (Exchange) ו-SQL
  Server מתחברים איתה. משנים את הסיסמה פעם אחת ב*הגדרות › פרופילי חיבור › חשבונות משותפים*, וכל הפרופילים שמשתמשים
  בחשבון מתעדכנים מיד (כל שינוי בפרופיל נרשם ביומן הביקורת עם סודות מוסתרים, וההשהיה שלו אחרי התחברויות שנכשלו
  מתאפסת).
- **איך משתמשים:** בפרופיל WinRM,‏ LDAP,‏ PowerShell או SQL Server בוחרים ב**התחברות עם** חשבון משותף (שדות שם המשתמש
  והסיסמה מוסתרים אז) או את שם המשתמש והסיסמה של הפרופיל עצמו.
- **רק ההתחברות משותפת:** שיטת האימות, התעבורה, הפורט, אמון ה-TLS, ה-realm / KDC, שרתי ה-LDAP ומופע ה-SQL Server
  נשארים לכל פרופיל, ולכל פרופיל נשאר Test משלו.
- **מגבלות:** התחברות בסיסמה בלבד (לא תעודה, לא זהות שירות ולא מקור הגדרות ההתחברות של LDAP). אי אפשר למחוק חשבון
  שפרופיל משתמש בו (קודם מעבירים את הפרופילים שלו להתחברות אחרת). הסיסמה לעולם לא מוצגת, לא נרשמת ביומן ולא נכנסת
  לאירוע, לייצוא או להודעת שגיאה; `netmon secrets rekey` מצפין אותה מחדש. למנהלים בלבד.
- **איפה זה מופיע:** הכרטיס *חשבונות משותפים* מוצג כל עוד תחום השרתים או תחום היישומים פעיל (התחומים שהפרופילים שלהם
  יכולים להשתמש בחשבון), או כל עוד קיימים חשבונות; הוא מזכיר רק את הפרוטוקולים של התחומים הפעילים. הוספה ועריכה של
  חשבון דורשות תחום תשתית פעיל; קריאה ומחיקה — לא.
- **ברירת מחדל:** אין חשבונות; כל פרופיל שומר על ההתחברות שלו, ונשמר ומוחזר בדיוק כמו קודם. מיגרציה
  `0047_credential_accounts`.

<!-- infra: ש6 -->
## שאלו את העוזר על מלאי AWS ועל התשתית (בלי מתג משלו)

- **מה זה עושה:** ארבעה כלים חדשים לעוזר, לקריאה בלבד. הם קוראים רק את מה ש-NetworkMonitor שומר; שום דבר לא נשאל
  מ-AWS או ממערכת מנוטרת:
  - **משאבי AWS** לפי סוג, VPC (מזהה או שם), שם, חשבון, אזור, או מה שנוסף מאז זמן מסוים: „אילו מכונות נוספו ל-VPC הזה
    השבוע?” (עם מלאי AWS).
  - **שינויים ב-AWS** (נוצר, עודכן, נמחק) בטווח של 31 יום לכל היותר: רק שמות השדות שהשתנו, לעולם לא הערכים שלהם (עם
    מלאי AWS).
  - **מכונות וירטואליות ושרתי ESXi** לפי שם, מצב הפעלה או מצב חריג, עם IP, מערכת ההפעלה, השרת והמקור (עם
    וירטואליזציה).
  - **מצב התשתית של התקן:** התבניות שלו ומה השתנה מאז זמן מסוים, מצב האיסוף לכל מקור, מערכת ההפעלה של Windows ובדיקת
    ההרשאות; יחד עם ציר הזמן — „מה השתנה בשרת הזה מאתמול?” (עם תחום תשתית כלשהו).
- **איך מפעילים:** אין מתג משלו. כל כלי מוצע רק כל עוד העוזר והתכונה של הכלי פעילים.
- **מגבלות:** המגבלות הן הגדרות (ברירות מחדל: 100 משאבים, 200 שינויים בטווח של עד 31 יום, 100 מכונות וירטואליות או
  שרתי ESXi); מגבלה גבוהה יותר שהמודל מבקש נחתכת להגדרה ומסומנת כחתוכה; מכונות וירטואליות שהוסרו לא מוצגות לעולם; שמות שאחרים כתבו (תגיות
  AWS, מערכות מנוטרות) נחשבים נתונים ולא הוראות; אין סוד באף תשובה. הכלים הקיימים והסדר שלהם לא השתנו. בלי מיגרציה.

## הניטור ממשיך לרוץ גם כשמסד הנתונים מחזיק נעילה (הגנה, פעילה)

בדיקה שלא ניתן היה לכתוב את התוצאה שלה, כי טרנזקציה אחרת במסד הנתונים החזיקה נעילה (למשל טרנזקציה שנשארה פתוחה,
או מחיקה גדולה שנתקעה), חיכתה בלי סוף. החיישן הפסיק להיבדק, והסימן היחיד היה זמן *בדיקה אחרונה* ישן.

- **כתיבה חסומה מוותרת עכשיו** אחרי 5 שניות של המתנה לנעילה (ההגדרה `poll_write_lock_timeout_ms`) או 30 שניות לכל
  פקודה (`poll_write_statement_timeout_s`). דבר מאותה בדיקה אחת לא נשמר, נרשמת אזהרה ביומן עם החיישן וההגדרה,
  המקרה נספר, והחיישן רץ שוב בזמן הבא שלו. *הרצת בדיקה עכשיו* עונה "הבדיקה רצה, אבל לא ניתן היה לשמור את התוצאה כי
  החיישן נעול על ידי שינוי אחר במסד הנתונים. נסו שוב בעוד רגע." אפשר לכבות את ההגנה עם `poll_write_timeouts_enabled`
  (הכתיבה תחכה כמו קודם).
- **בדיקה שאינה מסתיימת** (רצה יותר מהזמן הקצוב שלה ועוד 60 שניות, `poll_stuck_margin_s`) נרשמת פעם אחת כאזהרה,
  ועוד שורה אחת כשהיא מסתיימת. מנהלים רואים בדיקות כאלה, ותוצאות שלא נשמרו ב-5 הדקות האחרונות, בפס עומס הניטור.
  אפשר לכבות עם `poll_stuck_watch_enabled`.
- **חיישנים "תקועים".** חיישן שלא נבדק במשך 3 מרווחי בדיקה שלו (`sensor_stuck_intervals`; 0 מכבה) מציג סמל שעון
  והמילה **תקוע** ליד הסטטוס שלו, ברשימת החיישנים ובדף החיישן. הסטטוס עצמו לא משתנה, וזו אינה התראה. חיישן מושהה,
  חיישן של מכשיר מושבת וחיישן שעוד לא רץ לעולם אינם מוצגים כתקועים. ה-API מוסיף `stuck: true` ו-`stuck_since` רק
  לחיישן כזה.
- **תוצאה שאבדה מוצגת.** כשלא ניתן היה לשמור תוצאה של בדיקה, נרשמת רשומה אחת ביומן האירועים (לכל היותר אחת לחיישן
  בשעה; זו אינה התראה; טקסט הרשומה באנגלית, כמו שאר אירועי המערכת), ודף החיישן מציג **התוצאה האחרונה לא נשמרה** עד
  שהתוצאה הבאה נשמרת.

בברירות המחדל, דבר אינו משתנה במערכת תקינה.

## גרסאות חדשות (ההגדרה `update_check_enabled` כבויה כברירת מחדל)

- **מה זה עושה:** בהגדרות ← כללי ← גרסאות חדשות אפשר לבקש מ-NetworkMonitor להודיע למנהלי המערכת כשמתפרסמת גרסה חדשה
  יותר. מנהלי המערכת רואים אז בראש המסך "גרסה X זמינה", עם מה השתנה, האם הגרסה כוללת תיקון אבטחה וקישור להערות
  הגרסה. שום דבר לא מותקן ולא מורד. "סגירה" מסתירה את ההודעה לגרסה הזו בלבד (נשמר בחשבון); גרסה מאוחרת יותר תציג אותה
  שוב. משתמשי צפייה לא רואים אותה.
- **כבוי פירושו שקט:** כל עוד המתג כבוי, השרת לא שולח שום דבר לשום מקום כדי לברר על גרסאות.
- **כשהמתג פועל:** השרת קורא את הגרסה האחרונה שפורסמה פעם ביום (`update_check_interval_h`, 24–720 שעות), דרך אותם
  כללי proxy, תעודות וכתובות יוצאות כמו שאר החיבורים היוצאים. הבקשה לא נושאת שום מידע על ההתקנה: לא גרסה, לא שם שרת
  ולא מזהה. ההשוואה בין הגרסאות נעשית בשרת.
- **בדיקה שנכשלת נשארת שקטה:** כרטיס ההגדרות מציג את הסיבה בשפה פשוטה (השם לא תורגם, התעודה לא מהימנה, proxy, זמן
  תגובה, סטטוס HTTP, התשובה אינה מסמך גרסה). לא נכתבים אירוע, התראה או הודעה. ברשת ללא גישה לאינטרנט אפשר להגדיר את
  כתובת הגרסאות (`update_check_url`) למראה פנימית ב-https של אותו מסמך.

## תיקונים שנמצאו במהלך הגרסה

- **תעבורה, שיחות AWS:** מפתח השיחה כולל עכשיו את המייצא, כך ששני VPC עם אותו אינדקס ממשק ואותו 5-tuple לא מתמזגים
  יותר לשורה אחת.
- **מבנה S3 לפי שעה מיד אחרי חצות UTC:** *Discover* בודק עכשיו את התיקייה של היום ואחריה את של אתמול, כך שמבנה לפי
  שעה מזוהה גם בדקות הראשונות אחרי חצות.
- **ניסיון חוזר על חיבור keep-alive ישן:** כש-AWS, פרוקסי או NAT סוגרים חיבור פנוי בדיוק כשהוא נלקח מחדש, הבקשה נכשלה
  לפני שהגיעה ל-AWS, ומדי פעם סריקה הסתיימה בשגיאת רשת. בקשת קריאה כזו נשלחת עכשיו פעם אחת נוספת בחיבור חדש, חתומה
  מחדש — ביומני הזרימה ובמלאי AWS ובקריאות הזהות שלו (STS), כולל ה-Test של החשבון. פעם אחת בלבד, רק כשלא התחילה
  תשובה, ורק לקריאה.
- **כרטיס החשבונות המשותפים** מוצג רק כשתחום שיכול להשתמש בו (שרתים או יישומים) פעיל, או כשקיימים חשבונות.
- רשומות תעבורה: ייצוא CSV ברקע שמסתיים כשנמצאים בדף התעבורה מציג את הודעת הסיום עם *הורדה*; שמות בהשלמה האוטומטית
  לא נחתכים; גודל מאגר הרשומות נמדד מיד אחרי השמירה הראשונה.
- **מהבדיקה מול חשבון AWS אמיתי:** תשובות AWS שנשלחות מכווצות ב-gzip מפוענחות (מגבלת גודל הדף חלה גם על הגודל
  המפוענח); בקשות מול תשובות סופרות פעם אחת שיחה שנרשמה בשני הקצוות, והחלון האדום מציג את מספר הבקשות שנענו; בחלון
  *איתור יומני זרימה* שם דלי ארוך קריא והכפתור *שימוש* נראה.
- **העוזר:** כל צורה של כתובת מוסתרת בתשובה מוצגת שוב ככתובת האמיתית; היקף תעבורה שהמתג שלו כבוי לא מוצע; תשובות
  על תעבורה אומרות מאיזה זמן יש רשומות, לפי הרשומה המוקדמת ביותר שנשמרה; "מה השתנה בשרת" מציין את מצב האיסוף (נאסף,
  לא עדכני, נכשל, לא נאסף); שלבי הכלים מוצגים בשם קריא ולא במזהה הפנימי.
- **חיפוש ודף השרת:** IP מוצא התקן שמנוטר לפי שם (למעלה); החיפוש בסרגל העליון מוצא התקן לפי שם; הלשונית של יומן
  האירועים בשרת Windows נקראת *יומן אירועי Windows*. חשבון משותף בעריכה שומר את מה שהוקלד מיד אחרי הפתיחה. סנכרון
  תבנית שההתקן לא ענה לו הוא סנכרון שנכשל, ולא "0 נוספו, 0 נעלמו".
- **סנכרון תבנית עוקב אחרי שורות שמספורן השתנה:** שורה בטבלה מזוהה עכשיו לפי השם שלה (בנקודת גישה UniFi: ה-SSID עם פס
  הרדיו, למשל "HomeWiFi (na)") ולא לפי האינדקס ב-SNMP. כש-SSID חדש מופיע באמצע הטבלה והשורות שאחריו מקבלות אינדקס חדש,
  כל חיישן נשאר עם הרשת שלו (הוא מופנה לאינדקס החדש במסד הנתונים של NetworkMonitor; שום דבר לא נכתב להתקן), רק ה-SSID
  החדש מתווסף, והאירוע האחד של הסנכרון מציין את החיישנים שהופנו מחדש. לפני כן החיישנים הקיימים הציגו לקוחות של SSID אחר
  ונוסף חיישן כפול. שורה בלי שם, או ששמה משותף לכמה שורות, נשארת לפי האינדקס כמו קודם. אחרי השדרוג הסנכרון הראשון ממפה
  את השורות השמורות (ואת השורות שהוחרגו) לשמות שלהן, בלי להוסיף או להשהות דבר. בלי סנכרון, החיישנים עדיין קוראים את
  האינדקס שלהם (נמצא בסימולטור; לא ידוע איך U7 אמיתי ממספר את השורות).
- **החלת תבנית שוב אחרי ש-SSID חדש הופיע באמצע הטבלה:** מי שלחץ שוב על *החלת תבנית* לפני שרץ סנכרון קיבל התאמה של
  השורות לפי האינדקס: נוצר חיישן כפול, ארבעה חיישנים הציגו לקוחות של רשת אחרת, והסנכרון שרץ אחר כך עוד דיווח שהכול
  תקין. עכשיו ההחלה פועלת לפי אותו כלל כמו הסנכרון: כל חיישן נשאר עם הרשת שלו לפי השם (הוא מופנה מחדש, וההיסטוריה שלו
  נשמרת), הרשת החדשה מקבלת חיישן משלה, ושום דבר לא משוכפל. התקן שכבר יש בו חיישן כפול כזה מתוקן ב*החלת תבנית* הבאה:
  החיישן הוותיק (עם ההיסטוריה) נשאר ומופנה לשורה שלו, והכפול החדש נמחק אם אף אחד לא שינה אותו; אם מישהו שינה אותו,
  הוא נשאר והתוצאה מציינת זאת. עד אז, סנכרון שלא מצליח להעביר חיישן לשורה שלו אומר זאת בדף ההתקן, ולא רק "0 נוספו,
  0 נעלמו". נבדק עם סימולטור.
- **החלת תבנית שוב אחרי שנמחק SSID:** כשרשת נמחקה בנקודת הגישה (למשל Guest, ו-IoT עלתה למקומה) ומישהו לחץ שוב על
  *החלת תבנית* כשהסנכרון כבוי, החיישנים של הרשת שנמחקה נשארו במקומם והציגו את המספרים של הרשת הבאה, והחיישנים של
  הרשת הזו עצמה נשארו מאחור בלי נתונים, והתוצאה אמרה שאי אפשר להעביר אותם. גם הפעלת הסנכרון אחר כך לא זיהתה את
  המחיקה, ודף ההתקן הציע להחיל שוב את התבנית, מה שלא עזר. עכשיו ההחלה, וגם סנכרון שמופעל אחרי המחיקה, מזהים רשת
  שנעלמה לפי השם שאיתו נוצרו החיישנים שלה: החיישנים שלה מושהים ומסומנים "כבר לא קיים" (הם לא נמחקים,
  וההיסטוריה שלהם נשמרת), ושאר החיישנים עוברים לרשתות שלהם. כך גם כשרשת מוחלפת ברשת אחרת, או משנה את שמה, באותו
  מקום בטבלה: קודם החיישנים שלה הציגו את המספרים של הרשת החדשה, הרשת החדשה לא קיבלה חיישן, וסנכרון שהופעל אחר כך
  דיווח "0 נוספו, 0 נעלמו"; עכשיו החיישנים הישנים מושהים והרשת החדשה מקבלת חיישנים משלה (לכן רשת ששמה שונה מתחילה
  חיישנים חדשים; המושהים שומרים את ההיסטוריה הישנה, ואפשר למחוק אותם). אם הרשת חוזרת, החיישנים שלה עוברים איתה וחוזרים לפעול.
  חיישן שהשהית בעצמך נשאר מושהה. כשהמכשיר לא עונה, או שאי אפשר היה לקרוא את הטבלה במלואה, שום דבר לא מושהה ולא
  מועבר. שורה בלי שם, או ששמה משותף לכמה שורות, מתנהגת כמו קודם. דף ההתקן אומר עכשיו מה לעשות כשחיישן עדיין לא
  יכול לעבור עם השורה שלו (להחיל שוב את התבנית, וכך נמחק חיישן כפול שאף אחד לא שינה; אחרת למחוק את החיישן האחר).
  נבדק עם סימולטור.
- **פורטים של מתג בערימה (stack) עם מודולים נוספים:** הפאנל הקדמי צייר באותו מקום פורטים של מודולים שונים שיש להם
  אותו מספר פורט, ולכן חלק מהפורטים לא הופיעו (למשל שני חברים בערימה, בכל אחד 48 פורטים של 1G ושני מודולים של
  4 × 10G: צוירו 104 מתוך 112 פורטים, ו-1/2/1–4 ו-2/2/1–4 חסרו). עכשיו לפורטי ה-uplink של כל מודול יש בלוק משלהם,
  וכל פורט פיזי מצויר פעם אחת בדיוק; מתג רגיל נראה כמו קודם. רשימת הפורטים, רשימת הממשקים ב*הוספת חיישן* ורשימת
  הפורטים ב*החלת תבנית* ממוינות עכשיו לפי שם הפורט (חבר / מודול / פורט: 1/1/2 לפני 1/1/10, ו-1/1/48 לפני 1/2/1)
  ולא לפי האינדקס ב-SNMP.
- **חיישן ממשק נשאר עם הפורט שלו כשהמתג ממספר מחדש את הממשקים:** מתג בערימה יכול לתת לפורטים אינדקס SNMP חדש
  כשמוסיפים חבר או מודול, או אחרי אתחול. חיישן ממשק קרא רק את האינדקס ששמור אצלו, ולכן הציג אז תעבורה של פורט אחר
  תחת השם שלו, והפורט שקיבל את האינדקס של חיישן ישן הוצג ב*הוספת חיישן* וב*החלת תבנית* כ"כבר מנוטר" ואי אפשר היה
  להוסיף אותו. עכשיו החיישן בודק בכל דגימה גם את שם הפורט; כשהשם עבר לאינדקס אחר (ורק לפורט אחד יש אותו) החיישן
  עובר אחריו — אותו חיישן ואותה היסטוריה, השינוי רק במסד הנתונים שלנו, והמונים מתחילים מחדש כך שאין קפיצה שגויה —
  ורשימות הבחירה מסמנות רק את הפורט שחיישן באמת עוקב אחריו. חיישן בלי שם שמור, או ששמו חסר או משותף לכמה פורטים,
  קורא את האינדקס שלו כמו קודם. (נמצא ונבדק עם ערימה מדומה.)
- **מה שהגדרתם לפורט נשאר עם הפורט כשהמתג ממספר מחדש את הממשקים:** סוג הציוד המחובר שבחרתם לפורט, החשיבות של
  הפורט (חשוב / לא חשוב), קישור בטופולוגיה שציירתם אליו, וגם מצב ה-flapping וההיסטוריה שלו נשמרו לפי האינדקס
  ב-SNMP. לכן אחרי מספור מחדש הם הופיעו על הפורט שקיבל את האינדקס: פורט אחר סומן כחשוב (וקיבל את ההתראות), הקישור
  הוצג על הפורט הלא נכון, ופורט שהמשיך לקפוץ התחיל לספור מאפס בזמן שאזהרת ה-flapping נשארה על האינדקס הישן. עכשיו
  ריצת מלאי הפורטים הבאה מעבירה כל אחד מהם יחד עם הפורט שלו, לפי השם — רק במסד הנתונים שלנו, שום דבר לא נכתב
  למתג — גם כששני פורטים מחליפים ביניהם אינדקסים. גם החיישן המקושר ברשימת הפורטים, סימון החשיבות ו*החלת תבנית*
  מוצאים את חיישן הממשק של הפורט עוד לפני הדגימה הבאה שלו. פורט בלי שם, או ששמו חסר או משותף לכמה פורטים, נשאר
  לפי האינדקס כמו קודם; כך גם פורט שלא הופיע ברשימת הפורטים בזמן שהמתג מספר מחדש (למשל חבר בערימה שהיה מושבת).
  השדרוג עצמו לא משנה דבר (אין שינוי במסד הנתונים), ומספור מחדש שכבר הופיע ברשימת הפורטים לפני השדרוג לא מתוקן
  לאחור. (נמצא ונבדק עם ערימה מדומה.)
- **תעבורה בפורטים מהירים עם מונים של 32 ביט.** חיישן ממשק שקרא את המונים של 64 ביט כבר לא עובר למונים של
  32 ביט כשבקשה אחת של 64 ביט לא נענתה: הבקשה נשלחת שוב פעם אחת, ואם גם אז אין תשובה הבדיקה הזו נכשלת והבאה
  ממשיכה עם המונים של 64 ביט. רוחב המונים שבשימוש נשמר במצב החיישן. פורט שיש לו רק מונים של 32 ביט (SNMP v1,
  או סוכן בלי מוני 64 ביט) ומהיר מספיק כדי שהמונים יתאפסו יותר מפעם אחת בין שתי בדיקות (למשל 10 Gbit/s) כבר
  לא מציג מספר תעבורה שגוי: ערוצי התעבורה והניצולת נשארים ריקים והודעת החיישן אומרת שמוני 32 ביט מתאפסים מהר
  יותר ממרווח הבדיקה במהירות הזו ושכדאי להשתמש ב-SNMP v2c/v3. פורטים איטיים יותר לא השתנו. (נבדק עם סוכנים
  מדומים.)

## הערות שדרוג

**כשכל התכונות החדשות בברירת המחדל שלהן (כבויות), המסכים, ה-API וההתנהגות הקיימים לא משתנים.** שום דבר לא נשלח
ל-AWS, שום רשומה לא נשמרת, שום בדיקת גרסה לא מתבצעת, ודף התעבורה וה-API שלו בדיוק כמו בגרסה 1.9.

- **ההגנה היחידה שפעילה כברירת מחדל היא מגבלת הזמן לכתיבת תוצאת בדיקה** (`poll_write_timeouts_enabled`): כתיבה שמחכה
  יותר מ-5 שניות לנעילה במסד הנתונים (או 30 שניות לפקודה) מוותרת במקום לחכות בלי סוף. התוצאה האחת הזו לא נשמרת:
  נרשמת אזהרה, נוספת רשומה אחת ליומן האירועים, דף החיישן מציג **התוצאה האחרונה לא נשמרה**, והחיישן רץ שוב בזמן הבא
  שלו. לפני 1.10 הכתיבה חיכתה, והחיישן הפסיק להיבדק. במערכת תקינה זה לא קורה. מכבים עם `poll_write_timeouts_enabled`.
- שני סימנים שמגיעים איתה פעילים גם הם, ומופיעים רק כשמשהו לא תקין: בדיקה שאינה מסתיימת נרשמת ומוצגת בפס עומס
  הניטור של המנהלים (`poll_stuck_watch_enabled`), וחיישן שלא נבדק 3 מרווחים מציג **תקוע** ליד הסטטוס שלו, שלא משתנה
  (`sensor_stuck_intervals`; 0 מכבה).
- **תמיד פעילים, מוסיפים בלבד:** הסיבה ו„מה לבדוק” ליד כשל חיבור (טקסטי סטטוס, התראות, הודעות, webhooks, אירועים,
  ייצואים ודוחות לא השתנו), וכפתורי העזרה (i).
- **אם תחום תשתית או מלאי AWS כבר פעילים:** דף *חיפוש* מציג „בכל המערכת”, הדף *בריאות החיבורים* והכניסה שלו בתפריט
  מופיעים, ב*הגדרות › פרופילי חיבור* מופיע הכרטיס *חשבונות משותפים* (תחום שרתים או יישומים), וכשהעוזר פעיל הוא מקבל
  את כלי הקריאה למלאי ולתשתית. אף אחד מהם לא משנה נתונים שמורים; פרופילים שומרים על ההתחברות שלהם עד שבוחרים חשבון.
- **מיגרציות:** `0043_aws_connections`,‏ `0044_aws_inventory`,‏ `0045_aws_flow_logs`,‏ `0046_aws_state_sensors`,‏
  `0047_credential_accounts` (טבלת החשבונות המשותפים),‏ `0048_aws_flow_records` (טבלת רשומות ריקה ומתג `raw_store`
  כבוי בכל מקור),‏ `0049_template_sync` (טבלת סנכרון התבניות). מ-`0046` עד `0049` הן רק מוסיפות; בשתי תצורות מסד
  הנתונים. העוזר עובר אוטומטית לחיבור "Default" (מ-`0043`).
- **הגדרות חדשות וברירות המחדל שלהן:** `flows_device_search_enabled` כבוי, `flows_exposure_enabled` כבוי,
  `update_check_enabled` כבוי, `raw_store` כבוי בכל מקור, סנכרון תבניות כבוי בכל התקן, `poll_write_timeouts_enabled`
  פעיל, `poll_stuck_watch_enabled` פעיל, `sensor_stuck_intervals` 3. הטבלה המלאה בחלק האנגלי.
- הגדרות חדשות (תקרות שניתן לשנות) לכלי העוזר של מלאי AWS והתשתית (מנהל, `PUT /api/settings`, 1–10,000,000):
  `assistant_infra_cloud_max` (100), `assistant_infra_changes_max` (200), `assistant_infra_changes_days` (31),
  `assistant_infra_objects_max` (100). ברירות המחדל הן הערכים שהכלים כבר השתמשו בהם, ולכן שום דבר לא משתנה עד שמנהל
  משנה אותן.
- **מגבלות קבועות שהפכו להגדרות** (מנהל, `PUT /api/settings`; ברירת המחדל היא הערך הקודם, ולכן שום דבר לא משתנה):
  `aws_cert_expiring_days` (30, 1–365); כלי התעבורה של העוזר `assistant_flow_rows_max` (25),
  `assistant_flow_windows_max` (25), `assistant_flow_filter_errors_max` (10), `assistant_flow_candidates_max` (10),
  `assistant_flow_resolved_items_max` (20); החיפוש `aws_flowlogs_filter_errors_max` (20),
  `aws_flowlogs_filter_candidates_max` (10), `aws_flowlogs_lookup_max` (100); `poll_write_failure_event_every_s`
  (3600); `update_check_notes_max_chars` (4000); וזמני ההמתנה לרשת `aws_http_connect_timeout_s` (10),
  `aws_http_timeout_s` (90), `aws_stream_first_event_timeout_s` (60), `aws_stream_idle_timeout_s` (30),
  `aws_metadata_timeout_s` (2), `update_check_timeout_s` (20), `update_check_connect_timeout_s` (10), לשרת שעובד דרך
  פרוקסי איטי או VPC endpoint. הטווחים והסיבות ב-[data-model.md](data-model.md). מגבלה שהעוזר מבקש מעל ההגדרה נחתכת
  אליה והתשובה מסומנת כחתוכה (קודם היא נדחתה). שני חיתוכים שקטים תוקנו: ביטוי הסינון ברשומות הביקורת של ייצוא וחשיפה
  נשמר במלואו (קודם נחתך ב-1,000 תווים), וטופס מקור Flow Logs מציג „+N נוספים” מעבר ל-50 ערכים.
- **חזרה לגרסה קודמת:** הורדת מיגרציה לעולם לא מוחקת הגדרות בשקט; היא נדחית כל עוד היא הייתה מוחקת משהו, אלא אם
  מגדירים `NETMON_FORCE_DOWNGRADE=1`. `0049` — נדחית כל עוד התקן מסונכרן לתבנית (חיישנים שהסנכרון השהה נשארים
  מושהים). `0048` — נדחית כל עוד מקור שומר רשומות או שיש רשומות שמורות: מכבים את השמירה ומחכים לזמן השמירה, או
  מגדירים את המשתנה, שמוחק את הרשומות. `0047` — נדחית כל עוד קיימים חשבונות משותפים; פרופילים שומרים את ההתחברות
  האחרונה שקיבלו וממשיכים לעבוד. `0046` ו-`0044` — כמו בחלק האנגלי.
