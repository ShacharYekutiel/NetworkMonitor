# AWS inventory and cloud map — 1.10.0 scope and deviations

**Implemented in 1.10.0.** Feature `aws_inventory`, **OFF by default**. Contract source: `origin/phase4-0a`
(architecture.md § 15.2, data-model.md "[4] Cloud", api.md "[4] Cloud inventory"). This page records what 1.10.0
implements and every place it differs from that contract. The contract documents are updated with the same
deviations. Admin guide: [setup/aws-inventory.md](../setup/aws-inventory.md) (Hebrew:
[setup/aws-inventory.he.md](../setup/aws-inventory.he.md)).

## Rules (unchanged from the contract)
- Read-only towards AWS: only `Describe*`, `ec2:DescribeRegions` and `sts:GetCallerIdentity` (credentials come from
  the shared AWS connection, part 1 of 1.10.0). NetworkMonitor creates nothing in AWS. The inventory's HTTP client
  may send only `INVENTORY_OPERATIONS` (= `project.required_actions()`), on top of the transport's read-only rule.
- The expected IAM policy lists exactly `project.required_actions()`; a test keeps the registry and the policy equal.
- No secrets in responses, logs, events or exports (the ExternalId is write-only: `external_id_set` only, never
  audited). AWS error **messages** are never stored or logged, only the error code (an `UnauthorizedOperation`
  message can carry an encoded policy document).
- Only the `Name` tag and the tag keys the admin lists are stored.
- Feature OFF: no AWS call, every route `409 feature_disabled`, the stored inventory is kept.

## Scope

| In 1.10.0 | Calls (EC2, query protocol) |
|---|---|
| Accounts and regions (typed in, or all enabled regions) | `DescribeRegions` |
| VPCs, subnets, route tables | `DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables` |
| Gateways as objects | `DescribeInternetGateways`, `DescribeEgressOnlyInternetGateways`, `DescribeNatGateways` |
| Peering, transit gateways and attachments as objects | `DescribeVpcPeeringConnections`, `DescribeTransitGateways`, `DescribeTransitGatewayAttachments` |
| ENIs with their owner, instances (id, name, type, state, IPs, ENIs) | `DescribeNetworkInterfaces`, `DescribeInstances` |
| Security groups and NACLs, read-only views | `DescribeSecurityGroups`, `DescribeSecurityGroupRules`, `DescribeNetworkAcls` |
| Identity check | `sts:GetCallerIdentity` |
| [1.11] Site-to-site VPN connections (H12: a `router` in the cloud device list) | `DescribeVpnConnections` (not paginated by AWS) |

Out of 1.10.0 (each is one registry entry + one policy line later; collector, tables and API do not change):
VPC endpoints, managed prefix lists, TGW route tables and `SearchTransitGatewayRoutes`, TGW peering / Connect, VPN
gateways / connections / customer gateways, Elastic IP addresses (public IPs come from the ENI association), Direct
Connect, CloudWatch. Also out (coordinator): TGW flow logs, alert rules on AWS changes, the assistant's cloud tools,
the path-trace continuation. `DescribeFlowLogs` (flow-log discovery) belongs to the flow-log part (network lead).

## Routes (as implemented)

| Route | Notes |
|---|---|
| `GET/POST /api/cloud/accounts`, `GET/PATCH/DELETE /api/cloud/accounts/{id}` | admin + session for writes; audited `aws_account.*` without the ExternalId; changing `account_id` or deleting purges the account's `aws_resources` / `aws_ip_index` (change records stay until retention) |
| `POST /api/cloud/refresh` `{"account_id": "<12 digits>" \| null}` | contract: `202 {"started"}`, `409 conflict` while a refresh runs; null = every enabled account, one named account is refreshed even when disabled |
| `GET /api/cloud/status` | per account: last / next refresh, running, queued, status (per region `errors` {action: code}, `truncated`, `baseline`, counts) |
| `GET /api/cloud/resources`, `GET /api/cloud/resources/{id}` | `flows` is always `null` (traffic is in the flow views) |
| `GET /api/cloud/graph` | `level=structure` only |
| `GET /api/cloud/changes` | cursor page |
| `GET /api/cloud/ip/{ip}`, `POST /api/cloud/lookup` | `site` / `named_cidr` are always `null` |
| `POST /api/cloud/test`, `GET /api/cloud/policy` | the account Test and the expected policy (deviation 6) |

## Deviations from the contract
1. **No hard-coded ceilings.** Every fixed bound of the contract is a setting (`AWS_LIMITS` / `AWS_OTHER` in
   `services/settings.py`) whose default is the contract value: `aws_inventory_interval_min` (15; 5–1440),
   `aws_change_retention_days` (180; 7–3650), pages per call `aws_inventory_max_pages` (200; 0 = no limit),
   concurrent calls per account `aws_inventory_concurrency` (4; 1–64), size of one stored projection
   `aws_inventory_max_row_kb` (256; 0 = no limit), size of one answer `aws_inventory_max_page_mb` (64; 0 = no limit;
   a larger answer fails that call as `invalid_response`). New settings: **`aws_deleted_keep_days`** (30; 1–3650:
   how long a deleted resource stays resolvable, the contract's fixed 30 days) and **`aws_inventory_tag_keys`** (the
   contract's `aws_cloud.tag_keys`; default none, at most 50 keys). Regions per account have no cap. A capped read is
   recorded `truncated` and never counts as a deletion. The settings live in the general settings (*Settings → AWS
   → AWS inventory → Limits*), not in `/api/cloud/settings` (deviation 8).
2. **State sensors:** only `aws_tgw_attachment` (state from the last refresh, no AWS call; migration 0046).
   `aws_vpn_connection`, `aws_dx_*` need the VPN / DX inventory that is out of 1.10.0. The type is feature-owned
   (`FEATURE_TYPES`): create / test `409 feature_disabled` while OFF, an existing sensor reports a warning; templates
   cannot add it.
3. **Graph:** only level 1 (`structure`) is served by the inventory; `level=overlay` / `flow_only` answer
   `422 unsupported_option` (the traffic levels belong to the flow-log part; the contract's `409 feature_disabled`
   per level and "richest available" default do not apply — the default is `structure`). Nodes carry `count` (ENIs
   folded into a collapsed subnet); node types add `account`, `internet` and `external` (the boundary: a peer VPC,
   TGW or VPN / DX resource that is not in the inventory). `stale_regions` lists account:region pairs whose last
   refresh was not complete.
4. **ENI owner:** the ENI projection adds `owner_kind` / `owner_id` (pure `project.eni_owner`): `ec2_instance`,
   `elb`, `lambda`, `nat_gateway`, `vpc_endpoint`, `tgw`, `efs`, `rds`, `other_requester_managed`, `unknown`.
5. **Lookup interface** for the flow views (below) and **`POST /api/cloud/lookup`** — not in the contract.
6. **Account Test and expected policy:** `POST /api/cloud/test` takes `{"account_id": <row id> | null, "account":
   partial | null}` — one saved account (optionally with unsaved changes) or one unsaved account; the contract's
   "null = every enabled account" is not implemented. Steps: the connection chain, `account` (the identity is in the
   account; `account_mismatch`), `regions`, `ec2:<first region>`, `permissions` (refused = warning
   `missing:<action>`). No `directconnect:<region>` step (Direct Connect is out). The result of a saved account
   without changes is kept in `last_test`. `GET /api/cloud/policy` returns `{"actions", "policy"}`
   (`testacct.expected_policy()`). Rate-limited per user (`429 rate_limited`).
7. **Refresh semantics made explicit:** the baseline is per (account, region, type); a resource is deleted after
   `MISSED_TO_DELETE` = 2 consecutive complete misses; a derived type (subnet ← route tables / NACLs, security group
   ← rules) is left unchanged when a call it is built from failed or was truncated; a region no longer listed (or no
   longer enabled with all-regions) is purged; the identity must be in the account before anything is written.
8. **Not in 1.10.0** (contract items left out):
   - change records written into the **device timeline**;
   - the **"create cloud device"** button (`POST /api/cloud/accounts/{id}/device`); `aws_accounts.device_id` exists
     but is only set through the account API;
   - **`/api/cloud/settings`** (sites, named CIDRs, `eni_change_ignore_types`, `suggested_sites`): the settings are
     the general settings of deviation 1; sites and named CIDRs are not implemented;
   - **`DescribeFlowLogs` discovery** — belongs to the flow-log part (`/api/aws/flowlogs`, its own Discover).

## Lookup (inventory ↔ flow views; agreed with the network lead)
`netmon.cloud.lookup`: `Lookup` protocol with `available()`, `resolve_ips(ips, *, vpc_id=None, account_id=None)`,
`resolve_enis(eni_ids)`, `names(ids)`; result type `CloudRef(ip, eni_id, subnet_id, vpc_id, account_id, region,
name, owner_kind, owner_id, ip_kind, deleted_at)`. The flow-log part reaches it through `for_runtime(rt)`
(`aws/flowlogs/names.py`).
- Batch calls; unknown keys are absent; never raises for "not found".
- Feature OFF or no inventory → `NullLookup` (all empty, `available()` False): flow-only mode is untouched.
- Colliding private IPs (overlapping ranges in several VPCs / accounts): scope the batch with `vpc_id=` /
  `account_id=`, or pass `(ip, vpc_id)` pairs (result keys are the queries as given). Without a scope the live ENI
  wins, then a stable order. The flow views resolve by ENI id first whenever a record has it.
- Deleted ENIs stay resolvable while their rows are kept (`aws_deleted_keep_days`, 30 days by default);
  `deleted_at` lets the views mark them.
- `names` takes resource ids and 12-digit account ids (the name typed on the Accounts form).
- HTTP: `GET /api/cloud/ip/{ip}` (contract) and `POST /api/cloud/lookup` `{"ips": [...], "ids": [...]}` (optional
  `vpc_id` / `account_id` scope).

## Milestones
All done in 1.10.0.
P1 projections / registry / diff · P2 EC2 reader · P3 structure graph · P4 lookup — pure, before the `aws` branch.
M5 migration `0044_aws_inventory` (after `0043_aws_connections`) + accounts API · M6 collector · M7 API + e2e ·
M8 `aws_tgw_attachment` sensor (migration `0046_aws_state_sensors`, after `0045_aws_flow_logs`) · M9 UI (he / en:
AWS inventory card in *Settings → AWS*, the *Cloud* page, (i) help, settings search) · M10 docs (setup guide en / he,
expected IAM policy, account Test, release and upgrade notes below).

## Migrations
- `0044_aws_inventory` (after `0043`): `aws_accounts`, `aws_resources`, `aws_resource_changes`, `aws_ip_index` and
  their indexes; plain idempotent SQL, both database modes; no setting, no existing table, no data touched.
  `aws_accounts.connection_id` is `ON DELETE RESTRICT` (a connection used by an account cannot be deleted).
  Downgrade **refused** while AWS accounts are configured unless `NETMON_FORCE_DOWNGRADE=1`, which drops the four
  tables with the accounts (the inventory itself is re-read at the next refresh).
- `0046_aws_state_sensors` (after `0045_aws_flow_logs`): `sensors_type_check` rewritten with `aws_tgw_attachment`.
  Downgrade **refused** while `aws_tgw_attachment` sensors exist unless `NETMON_FORCE_DOWNGRADE=1`, which deletes
  them (their channels cascade).

## Release notes (proposed)

For the coordinator to merge into `docs/release-notes-1.10.md`:

```markdown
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
```

## Upgrade notes

```markdown
- **AWS inventory:** migrations `0044_aws_inventory` (four new tables) and `0046_aws_state_sensors` (the sensor type
  `aws_tgw_attachment`); both database modes, no existing data touched. The feature is **OFF** after the upgrade:
  nothing calls AWS and no screen changes until you turn it on and add an account.
- **Rollback:** the `0046` downgrade is refused while AWS transit gateway attachment sensors exist (delete them, or
  set `NETMON_FORCE_DOWNGRADE=1` to delete them with the downgrade). The `0044` downgrade is refused while AWS
  accounts are configured (delete them in Settings → AWS, or set `NETMON_FORCE_DOWNGRADE=1` to drop them).
```
