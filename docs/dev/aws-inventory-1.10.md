# AWS inventory and cloud map — 1.10.0 scope and deviations

Feature `aws_inventory`, **OFF by default**. Contract source: `origin/phase4-0a` (architecture.md § 15.2,
data-model.md "[4] Cloud", api.md "[4] Cloud inventory"). This page records what 1.10.0 implements and every place
it differs from that contract. The contract documents are updated with the same deviations when the code lands.

## Rules (unchanged from the contract)
- Read-only towards AWS: only `Describe*` and `sts:GetCallerIdentity` (credentials come from the shared AWS
  connection, part 1 of 1.10.0). NetworkMonitor creates nothing in AWS.
- The connection's IAM policy lists exactly the actions below; a test keeps the registry and the policy equal.
- No secrets in responses, logs, events or exports. AWS error **messages** are never stored or logged, only the error
  code (an `UnauthorizedOperation` message can carry an encoded policy document).
- Only the `Name` tag and the tag keys the admin lists are stored.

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

Out of 1.10.0 (each is one registry entry + one policy line later; collector, tables and API do not change):
VPC endpoints, managed prefix lists, TGW route tables and `SearchTransitGatewayRoutes`, TGW peering / Connect, VPN
gateways / connections / customer gateways, Elastic IP addresses (public IPs come from the ENI association), Direct
Connect, CloudWatch. Also out (coordinator): TGW flow logs, alert rules on AWS changes, the assistant's cloud tools,
the path-trace continuation. `DescribeFlowLogs` belongs to the flow-log part (network lead).

## Deviations from the contract
1. **No hard-coded ceilings.** Every fixed bound of the contract is a setting whose default is the contract value:
   pages per call `aws_inventory_max_pages` (200; 0 = no limit), concurrent calls per account
   `aws_inventory_concurrency` (4), size of one stored projection `aws_inventory_max_row_kb` (256), page size of one
   answer `aws_inventory_max_page_mb` (64), regions per account, `tag_keys`, `named_cidrs`. A capped read is recorded
   `truncated` and never counts as a deletion.
2. **State sensors:** only `aws_tgw_attachment` (state from the last refresh). `aws_vpn_connection`, `aws_dx_*`
   need the VPN / DX inventory that is out of 1.10.0 (owner decision pending; default: later).
3. **Graph:** nodes carry `count` (ENIs folded into a collapsed subnet); node types add `account`, `internet` and
   `external` (the boundary: a peer VPC, TGW or VPN / DX resource that is not in the inventory). Only level 1
   (`structure`) is served by the inventory; overlay / flow-only levels belong to the flow-log part.
4. **ENI owner:** the ENI projection adds `owner_kind` / `owner_id` (pure `project.eni_owner`): `ec2_instance`,
   `elb`, `lambda`, `nat_gateway`, `vpc_endpoint`, `tgw`, `efs`, `rds`, `other_requester_managed`, `unknown`.
5. **Lookup interface** for the flow views (below) — not in the contract.

## Lookup (inventory ↔ flow views; agreed with the network lead)
`netmon.cloud.lookup`: `Lookup` protocol with `available()`, `resolve_ips(ips, *, vpc_id=None, account_id=None)`,
`resolve_enis(eni_ids)`, `names(ids)`; result type `CloudRef(ip, eni_id, subnet_id, vpc_id, account_id, region,
name, owner_kind, owner_id, ip_kind, deleted_at)`.
- Batch calls; unknown keys are absent; never raises for "not found".
- Feature OFF or no inventory → `NullLookup` (all empty, `available()` False): flow-only mode is untouched.
- Colliding private IPs (overlapping ranges in several VPCs / accounts): scope the batch with `vpc_id=` /
  `account_id=`, or pass `(ip, vpc_id)` pairs (result keys are the queries as given). Without a scope the live ENI
  wins, then a stable order. The flow views resolve by ENI id first whenever a record has it.
- Deleted ENIs stay resolvable while their rows are kept (30 days); `deleted_at` lets the views mark them.
- `names` takes resource ids and 12-digit account ids (the name typed on the Accounts form).
- HTTP: `GET /api/cloud/ip/{ip}` (contract) and `POST /api/cloud/lookup` `{"ips": [...], "ids": [...]}`.

## Milestones
P1 projections / registry / diff · P2 EC2 reader · P3 structure graph · P4 lookup — pure, before the `aws` branch.
M5 migration 0044 (`0044_aws_inventory`, after 0043_aws_connections) + accounts API · M6 collector · M7 API + e2e · M8 `aws_tgw_attachment` sensor · M9 UI (he / en) ·
M10 docs (setup guide en / he, expected IAM policy, upgrade notes).
