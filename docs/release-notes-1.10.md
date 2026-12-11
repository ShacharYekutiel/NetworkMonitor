# NetworkMonitor 1.10.0: release notes (draft)

> Not released yet. This file collects the 1.10.0 notes; part 1 (shared AWS connections) and part 2 (VPC Flow
> Logs) are below; the AWS inventory and cloud map are the infrastructure line's notes. Detail: [architecture.md § 19](architecture.md#aws-1-10),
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
- Not in 1.10.0: Transit Gateway flow logs, Parquet files, Firehose delivery, alert rules on traffic, the cloud map.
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
