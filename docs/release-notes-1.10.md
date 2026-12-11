# NetworkMonitor 1.10.0: release notes

> Released 10 December 2026. New: shared AWS connections, VPC Flow Logs and the AWS inventory with a cloud map (both
> OFF by default), help buttons on every form, and a Lenovo ENOS config-backup driver. Includes the 1.9.1 fixes. Detail: [architecture.md § 19](architecture.md#aws-1-10),
> [api.md § 1.10.0](api.md#aws-connections-1-10), [data-model.md § 1.10.0](data-model.md#aws-connections-1-10).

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
- **Read-only:** only `s3:ListBucket`, `s3:GetObject`, `logs:FilterLogEvents`, `ec2:DescribeFlowLogs` (optional) and
  the credential calls; the flow-log clients refuse anything else before it is sent.
- Not in 1.10.0: Transit Gateway flow logs, Parquet files, Firehose delivery, alert rules on traffic.
- Setup guide: [setup/aws-flow-logs.md](setup/aws-flow-logs.md) (Hebrew:
  [setup/aws-flow-logs.he.md](setup/aws-flow-logs.he.md)).
- Migration `0045_aws_flow_logs` (after `0044_aws_inventory`; both database modes). A rollback with sources
  configured is refused unless `NETMON_FORCE_DOWNGRADE=1`, which deletes the cloud flow data.

## Connection failures in plain words

- Every connection failure the product shows — the connection-profile Tests (vCenter / ESXi, NetApp ONTAP,
  WinRM / PSRP, SQL Server, LDAP / Exchange, HTTP API, SSH, SNMP), the infra collection status, the sensor check
  results and the sensor page, the LDAP test, the SMTP test, the notification channel Tests (webhook, Teams,
  Telegram, email) and the assistant's Bedrock endpoint step — now names the **cause** (certificate not trusted /
  expired / for another name, TLS, proxy, DNS, refused, timeout, unreachable) and **what to check**, in English and
  Hebrew. For a certificate that is not trusted (a corporate or self-signed CA), the hint names `deploy/certs`
  (read from `/etc/netmon/certs`) or `NETMON_EXTRA_CA_FILE`, then a restart.
- Additive API fields only (`cause` / `hints`; see api.md "[1.10.0] Connection-failure causes"). **Sensor status
  messages are unchanged**, so alerts, notifications, webhooks, events, exports and reports read exactly as before.
- The `http_api` and `storage_api` connection Tests now fail the connect step for a name that does not resolve
  (it was an internal error, 500).

## Config backup

- **New driver, Lenovo ENOS** (unverified; ThinkSystem / RackSwitch NE- and G-series): `enable`, the session-only `terminal-length 0`, `show running-config` (show only), matched by the template `lenovo_enos` or the exact sysObjectID `1.3.6.1.4.1.19046.1.18.27`; needs an account that can enter Privileged EXEC.

## Upgrade notes — what moves, no action needed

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
- **Key rotation:** `netmon secrets rekey` now also re-encrypts the AWS connection secrets.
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

## Also in this release

- The 1.9.1 fixes (Kerberos with SSO in the same realm; the Exchange service name).
- Operations: a completion message no longer appears over its own dialog, and an export file shows when it
  expires.
- **Help buttons (i)** next to the fields of every form, always on, in English and Hebrew.
- VPC Flow Logs: when S3 objects cannot be read, the source health says why (`failed_objects:<code>`); every AWS
  *Test* step now shows the real network cause (untrusted certificate of a TLS-inspecting proxy, proxy refusal, DNS,
  timeout) with hints, e.g. add the corporate root CA to `deploy/certs`.
- Dependencies: a status change that arrives during the first load no longer triggers a second, unneeded load.
- Migrations `0043_aws_connections`, `0044_aws_inventory`, `0045_aws_flow_logs`, `0046_aws_state_sensors`. A pre-deploy database backup is
  taken automatically; the database is never rolled back automatically.

## Known issues

- **Not yet fully tested against a real AWS account:** the AWS connections, VPC Flow Logs and the AWS inventory were
  verified against an AWS simulation that checks request signing. A first run against a real account stopped at a
  TLS-inspecting proxy (fixed by adding the corporate root CA). Run *Test* on the connection, the flow-log source and
  the inventory account after the upgrade before relying on them.
- **Lenovo ENOS driver:** verified against a simulation only, not yet against a real switch.

---

## בקצרה (עברית)

**חדש:** חיבורי AWS משותפים בהגדרות › AWS (העוזר עובר אליהם אוטומטית, בלי שום פעולה); VPC Flow Logs מ-S3 או
CloudWatch; **מלאי AWS ומפת ענן**: חשבונות, VPC, רשתות, gateways, ממשקים ומכונות, רשימת משאבים, שינויים בין סריקות
וחיישן חדש למצב transit gateway attachment. Flow Logs והמלאי כבויים כברירת מחדל. כפתורי עזרה (i) ליד השדות בכל
הטפסים, תמיד דלוקים. גיבוי קונפיג למתגי Lenovo ENOS (לא אומת מול מתג אמיתי).
המערכת רק קוראת מ-AWS ולעולם לא משנה בו דבר. היכולות של AWS נבדקו מול סימולציה, ועדיין לא עד הסוף מול חשבון אמיתי;
מאחורי פרוקסי שבודק HTTPS יש להוסיף את תעודת ה-CA הארגונית ל-`deploy/certs`.
כולל את תיקוני 1.9.1, ובנוסף: הודעת סיום לא מופיעה יותר מעל החלון שלה, וקובץ ייצוא מציג מתי יפוג.
ארבע מיגרציות למסד הנתונים (0043 עד 0046); גיבוי נלקח אוטומטית לפני הפריסה.
