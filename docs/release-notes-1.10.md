# NetworkMonitor 1.10.0: release notes (draft)

> Not released yet. This file collects the 1.10.0 notes; part 1 (shared AWS connections) is below, part 2 (AWS cloud
> view and VPC Flow Logs) is added when it lands. Detail: [architecture.md § 19](architecture.md#aws-1-10),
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
- Migration `0043_aws_connections`; works on TimescaleDB and plain PostgreSQL. A test database made from the
  `phase4-0a` branch is refused (recreate it).
