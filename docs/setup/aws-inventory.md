# AWS inventory and the cloud map (NetworkMonitor 1.10.0)

NetworkMonitor reads the network structure of your AWS accounts — VPCs, subnets, route tables, gateways, peering,
transit gateways and their attachments, network interfaces (ENIs), instances, security groups and network ACLs —
and draws it on the **Cloud** page. It only reads: it calls the EC2 `Describe*` actions listed in § 3,
`ec2:DescribeRegions` and `sts:GetCallerIdentity`, and never creates or changes anything in AWS. Scope and design:
[dev/aws-inventory-1.10.md](../dev/aws-inventory-1.10.md), [architecture.md § 15.2](../architecture.md).

Hebrew: [aws-inventory.he.md](aws-inventory.he.md).

## 1. Before you start

- Turn on **AWS inventory** in *Settings → Features* (OFF by default). While it is OFF no AWS call is made, every
  screen is as before (no *Cloud* menu, no inventory card) and the stored inventory is kept.
- An **AWS connection** in *Settings → AWS* (access key, IAM Roles Anywhere certificate, or the server's default
  credential chain). The connections are shared with the assistant and the VPC Flow Logs; a connection used by an
  inventory account cannot be deleted.
- For each account: its **12-digit account id** (examples here use `111122223333`) and the **regions** to read
  (typed, or all regions enabled in the account).
- The server must reach `sts.<region>.amazonaws.com` (or the connection's STS endpoint) and
  `ec2.<region>.amazonaws.com` for every region — directly, through the connection's proxy, or through interface VPC
  endpoints entered as *Endpoint overrides* (`ec2`, `sts`).

## 2. How NetworkMonitor reaches each account (access mode)

Each account names a connection and one access mode:

| Mode | Use it when | The identity that reads |
|---|---|---|
| `direct` | the connection's own identity is in this account | the connection's identity |
| `assume_role` | the connection is in another account (or you want a dedicated role) | a role **in this account**, assumed with `sts:AssumeRole` and an optional ExternalId |
| `ra_role` | the connection is IAM Roles Anywhere and the profile also allows another role | another role of the same Roles Anywhere profile (in the profile's account) |

- The role must be in the account being added; the form refuses a role ARN of another account.
- **ExternalId** (`assume_role` only) is write-only: it is never shown again (the form says *Set*). Leaving the field
  empty keeps the stored value as long as the mode stays `assume_role` and the role ARN is unchanged; typing a value
  replaces it; *Clear the stored ExternalId* removes it.
- The reading identity is checked at every refresh: `sts:GetCallerIdentity` must answer this account's id, otherwise
  nothing is read or written (`account_mismatch`).

Trust policy of the role in `111122223333` for `assume_role` (the principal is the connection's role, not its
session; with a Roles Anywhere connection add `sts:SetSourceIdentity` to `Action`):

```json
{"Version": "2012-10-17", "Statement": [
  {"Sid": "NetMonitorFromBase", "Effect": "Allow",
   "Principal": {"AWS": "arn:aws:iam::<connection account>:role/<connection role>"},
   "Action": "sts:AssumeRole",
   "Condition": {"StringEquals": {"sts:ExternalId": "<your ExternalId>"}}}]}
```

The connection's identity also needs `sts:AssumeRole` on `arn:aws:iam::111122223333:role/<role name>` in its own
permissions policy.

## 3. Permissions of the reading identity

Attach this identity policy to the identity that reads the account (the role, or the connection's identity for
`direct`). The card shows the same JSON under *Expected IAM policy* (**Copy**); the API serves it at
`GET /api/cloud/policy`. `Describe*` calls take no resource ARN, so `Resource` is `"*"`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "NetworkMonitorInventoryReadOnly",
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeEgressOnlyInternetGateways",
        "ec2:DescribeInstances",
        "ec2:DescribeInternetGateways",
        "ec2:DescribeNatGateways",
        "ec2:DescribeNetworkAcls",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DescribeRegions",
        "ec2:DescribeRouteTables",
        "ec2:DescribeSecurityGroupRules",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeSubnets",
        "ec2:DescribeTransitGatewayAttachments",
        "ec2:DescribeTransitGateways",
        "ec2:DescribeVpcPeeringConnections",
        "ec2:DescribeVpcs",
        "ec2:DescribeVpnConnections",
        "sts:GetCallerIdentity"
      ],
      "Resource": "*"
    }
  ]
}
```

[1.11] `ec2:DescribeVpnConnections` is new in 1.11 (site-to-site VPN connections). Its answer also carries the tunnels' pre-shared keys and the customer gateway configuration; NetworkMonitor drops them while reading and never stores, logs or returns them. Without this action the rest of the inventory still refreshes and the Test lists it as a missing permission.

These are the only operations the inventory may send (plus the credential calls of the connection and the role
hop); its HTTP client refuses any other request before it leaves the server. A service control policy (SCP) of your
AWS organisation can still refuse an action: the Test shows it.

## 4. Add the account

*Settings → AWS → AWS inventory → Add account*:

1. **Account ID** (12 digits) and a **Name** (shown on the map and in the flow views).
2. **Connection** and **access** (§ 2): mode, role ARN, ExternalId.
3. **Regions**: region codes separated by commas or lines (`eu-west-1, us-east-1`), or **All enabled regions** —
   then `ec2:DescribeRegions` is called at every refresh and newly enabled regions are picked up automatically.
4. **Test**. The steps:
   - `credentials`, `identity`, `hop` / `hop_identity` — the connection and the role hop, as in the connection Test;
   - `account` — the identity is in this account;
   - `regions` — `DescribeRegions`; every typed region must be enabled in the account;
   - `ec2:<region>` — one `DescribeVpcs` in the first region: the account is readable;
   - `permissions` — one small call per inventory action in that region. A refused action is a **warning**
     "Missing permission: `<action>`", never a failure: the inventory runs without that type until you add it.
   A failed step shows its code and hints with your values (§ 10). Tests are rate-limited per user. The last Test of
   a saved account is shown on its row (result, time, user, missing permissions).
5. **Save** with *Enabled*. The first refresh starts at the collector's next pass (within about 30 seconds).

## 5. What happens next

- **Refresh:** every enabled account is read every `aws_inventory_interval_min` minutes (15 by default). Accounts are
  read one after another, and the regions of an account one after another; at most `aws_inventory_concurrency`
  (4) AWS calls run at the same time for one account.
- **Refresh now** (one account, or *Refresh all now*) queues a refresh for the next pass; a single account is
  refreshed even when it is disabled. While a refresh runs, another request is refused ("A refresh is already
  running").
- **Status** per account and region on the card: last refresh, the account's error code, each failed call as
  `<action>: <AWS code>`, and the calls truncated by a limit.
- **Cloud page** (`/cloud`, menu *Cloud*, only while the feature is ON):
  - **Map** — the structure: account → VPC → subnets, with internet / egress-only / NAT gateways, transit gateways
    and their attachments, and VPC peering. What lies outside the inventory stops at one boundary node: *Internet*
    behind an internet gateway, *Outside the inventory* for a peer VPC or transit gateway of another account, region,
    or one you did not grant. Click a VPC to show or hide its ENIs and instances; click any other object for its
    details. A banner names the regions whose last refresh could not read everything.
  - **Resources** — every resource, filtered by account, region, VPC and type; search by name, id or CIDR;
    *Include deleted*.
  - **Changes** — what was created, updated or deleted between two refreshes.

## 6. Rules that keep the data correct

- The **first** successful read of a type in an account and region is the baseline: its resources are stored, no
  change records.
- A resource missing from **two complete refreshes in a row** is marked deleted. It is kept for
  `aws_deleted_keep_days` (30) days, so older flows keep its name; a resource that comes back is live again
  (`created`).
- A **failed or truncated** call never deletes anything and never records changes for its type. A subnet is left
  unchanged when the route-table or NACL call it is built from failed, and a security group when the rule call
  failed — never a false "updated".
- A region removed from the account, or no longer enabled in AWS (with *All enabled regions*), has its rows removed.
- **Deleting** an account, or changing its 12-digit id, removes its inventory (the change records stay until their
  retention); a new id starts from a new baseline.
- Only AWS **error codes** are stored or logged, never AWS's messages (an `UnauthorizedOperation` message can carry
  an encoded policy document). Only the `Name` tag and the tag keys you list are stored.

## 7. Settings

*Settings → AWS → AWS inventory → Limits*. Every limit is a setting; reaching one is recorded in the region's status.

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `aws_inventory_interval_min` | 15 | 5–1440 | minutes between two refreshes of each account |
| `aws_change_retention_days` | 180 | 7–3650 | days the change records are kept |
| `aws_deleted_keep_days` | 30 | 1–3650 | days a deleted resource stays known (older flows keep its name) |
| `aws_inventory_max_pages` | 200 | 0–1,000,000 | pages read from one `Describe*` call before it is recorded as truncated; 0 = no limit |
| `aws_inventory_concurrency` | 4 | 1–64 | AWS calls at the same time for one account |
| `aws_inventory_max_row_kb` | 256 | 0–65,536 | largest stored detail of one resource (longer lists are shortened and marked); 0 = no limit |
| `aws_inventory_max_page_mb` | 64 | 0–4096 | largest answer accepted from one AWS call (a larger one fails that call); 0 = no limit |
| `aws_inventory_tag_keys` | none | up to 50 keys | AWS tag keys stored besides `Name`; no other tag is ever stored |

## 8. Transit gateway attachment sensor

While the feature is ON, any device can get the sensor **AWS transit gateway attachment** (`aws_tgw_attachment`):
*Account* (12 digits), *Attachment ID* (`tgw-attach-…`) and, optionally, *Region*.

- The state comes from the last refresh: no extra AWS call.
- `available` is up; any other state is **down**, with the state in the message.
- Down when the attachment is not in the inventory, or was deleted.
- **Warning** "may be out of date" when the attachment is available but the last refresh could not read attachments
  (the call failed or was truncated).
- While the feature is OFF, an existing sensor shows a warning "The AWS inventory is OFF"; creating or testing one
  is refused. Templates cannot add this sensor.

## 9. Flow-log views

With the inventory ON, the VPC Flow Logs views ([aws-flow-logs.md](aws-flow-logs.md)) name ENIs, instances,
subnets and VPCs from the inventory (deleted ENIs too, while they are kept). Without it they work in flow-only
mode: ids and CIDR blocks.

## 10. Troubleshooting

| Code | Meaning / what to do |
|---|---|
| `account_mismatch` | the credentials are in another account: use a role in this account (`assume_role`), or the connection of this account, or correct the account id |
| `regions_not_enabled` | a typed region is not enabled (or does not exist): enable it in AWS (*Account → AWS Regions*) or remove it |
| `aws_ec2_access_denied` | `DescribeRegions` / `DescribeVpcs` was refused: attach the expected policy (§ 3); check the SCPs |
| Missing permission: `<action>` | a warning of the `permissions` step: add the action; that type is not read until then |
| `aws_network` | AWS could not be reached. The hints name the cause: a TLS-inspecting proxy re-signs HTTPS (put its root CA in `deploy/certs` or `NETMON_EXTRA_CA_FILE`, restart), DNS does not resolve the host, a timeout (a firewall drops port 443), then: allow `ec2.<region>.amazonaws.com` through the proxy, or add an interface VPC endpoint for `ec2` under *Endpoint overrides* |
| `aws_connection_unconfigured` | the connection is missing or incomplete |

Per-call codes in the status:

- `UnauthorizedOperation` — the action is missing from the reading identity's policy (or refused by an SCP).
- `RequestLimitExceeded` — AWS throttled the account: raise `aws_inventory_interval_min` or lower
  `aws_inventory_concurrency`.
- **Truncated** `<type>` — the call stopped at `aws_inventory_max_pages`: raise the limit (or 0 = no limit). A
  truncated type is never deleted, but it is not up to date either.
- `invalid_response` — the answer could not be read, for example a page larger than `aws_inventory_max_page_mb`:
  raise that limit. `network` / `timeout` — AWS was not reached for that call.
