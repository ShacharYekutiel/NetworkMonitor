# Reading Amazon VPC Flow Logs (NetworkMonitor 1.10.0)

NetworkMonitor reads VPC Flow Logs from where AWS already delivers them — an **S3 bucket** or a **CloudWatch Logs
log group** — and shows them on the Flows page (scope *AWS (VPC Flow Logs)*). It only reads: it never creates or
changes a flow log, a bucket, a log group or a policy. You create the flow log and the permissions with the steps
below. Design: [architecture.md § 15.2](../architecture.md#aws-flowlogs-1-10).

Hebrew: [aws-flow-logs.he.md](aws-flow-logs.he.md).

## 1. Before you start

- An **AWS connection** in *Settings → AWS* (access key, IAM Roles Anywhere certificate, or the server's default
  credential chain). A source can use the connection's identity directly or hop into a role (`assume_role` with an
  ExternalId, or another role of the same Roles Anywhere profile).
- Turn on **AWS VPC Flow Logs** in *Settings → Features* (it does not need *Flows*).
- The server must reach `s3.<region>.amazonaws.com` (or `<bucket>.s3.<region>.amazonaws.com`),
  `logs.<region>.amazonaws.com` and, optionally, `ec2.<region>.amazonaws.com` — directly, through the proxy of the
  connection, or through interface VPC endpoints entered as *Endpoint overrides* (`s3`, `logs`, `ec2`).

## 2. Create the flow log (AWS console or CLI)

Supported in 1.10.0: VPC, subnet and network-interface flow logs; destination **S3 (text format)** or **CloudWatch
Logs**; the default format or a custom format with any version 2–5 fields. Not supported: Transit Gateway flow logs,
Parquet files, Amazon Data Firehose.

Recommended custom format (VPC and subnet ids in every record, so traffic is grouped per VPC even without the AWS
inventory, and the direction is exact):

```
${version} ${account-id} ${vpc-id} ${subnet-id} ${instance-id} ${interface-id} ${srcaddr} ${dstaddr} ${srcport}
${dstport} ${protocol} ${packets} ${bytes} ${start} ${end} ${action} ${log-status} ${pkt-srcaddr} ${pkt-dstaddr}
${flow-direction}
```

S3 example (CLI, run by an AWS administrator, not by NetworkMonitor):

```
aws ec2 create-flow-logs --resource-type VPC --resource-ids vpc-0a1b2c3d4e5f67890 --traffic-type ALL \
  --log-destination-type s3 --log-destination arn:aws:s3:::example-flow-logs/central/ \
  --max-aggregation-interval 60 --log-format '<the format above on one line>'
```

CloudWatch Logs: `--log-destination-type cloud-watch-logs --log-group-name /aws/vpc/flowlogs
--deliver-logs-permission-arn <the delivery role>`.

## 3. Permissions of the reading identity

*Settings → AWS → VPC Flow Logs → (source) → Expected IAM policies* renders this JSON with your values. S3 source
(bucket `example-flow-logs`, prefix `central/`; an empty prefix gives `AWSLogs/*`):

```json
{"Version": "2012-10-17", "Statement": [
  {"Sid": "NetMonitorFlowLogsList", "Effect": "Allow", "Action": "s3:ListBucket",
   "Resource": "arn:aws:s3:::example-flow-logs",
   "Condition": {"StringLike": {"s3:prefix": ["central/AWSLogs/*"]}}},
  {"Sid": "NetMonitorFlowLogsRead", "Effect": "Allow", "Action": "s3:GetObject",
   "Resource": "arn:aws:s3:::example-flow-logs/central/AWSLogs/*"},
  {"Sid": "NetMonitorFlowLogsFormat", "Effect": "Allow", "Action": "ec2:DescribeFlowLogs", "Resource": "*"}]}
```

- `NetMonitorFlowLogsFormat` is optional: without it the format comes from the file header (S3) or from the field
  list you type (CloudWatch Logs), and the VPC from the records.
- Bucket encrypted with a KMS key: add `kms:Decrypt` on the key ARN, and allow the role in the key policy.
- Bucket in another account: the bucket policy must allow the same two S3 actions for the reading role (the panel
  renders that statement once a Test has shown the role).

CloudWatch Logs source:

```json
{"Version": "2012-10-17", "Statement": [
  {"Sid": "NetMonitorFlowLogsFilter", "Effect": "Allow", "Action": "logs:FilterLogEvents",
   "Resource": "arn:aws:logs:eu-west-1:123456789010:log-group:/aws/vpc/flowlogs:*"},
  {"Sid": "NetMonitorFlowLogsFormat", "Effect": "Allow", "Action": "ec2:DescribeFlowLogs", "Resource": "*"}]}
```

These are the only AWS operations the flow-log reader may send (plus the credential calls of the connection); any
other request is refused inside NetworkMonitor before it leaves the server.

## 4. Add the source in NetworkMonitor

1. *Settings → AWS → VPC Flow Logs → Discover flow logs*: choose the connection, access and region; NetworkMonitor
   lists the flow logs (`ec2:DescribeFlowLogs`) and **Use** fills the form. Without that permission add the source
   by hand.
2. S3: bucket, **bucket owner account** (sent as `x-amz-expected-bucket-owner` on every request), and the prefix —
   the part **before** `AWSLogs/` (empty when the flow log writes to the bucket root). Layout and hourly
   partitions are detected.
3. CloudWatch Logs: the log group (name or ARN), an optional stream prefix, and the field list when NetworkMonitor
   may not call `DescribeFlowLogs` (paste the `${…}` format).
4. **Test**. Each step shows what failed and a hint with your values (bucket, prefix, role ARN, log group). An
   enabled source can only be saved after a successful Test of its current values (switch:
   `aws_flowlogs_require_test`).
5. Save with *Enabled*. The first poll imports the last `lookback_h` hours (6 by default).

## 5. What to expect

- Each source keeps its own position (an object register for S3, an ingestion-time cursor for CloudWatch Logs): a
  restart neither loses nor duplicates records.
- CloudWatch Logs: each poll re-reads `cwl_overlap_s` (20 min) of event time to catch late events — about 5× the new
  data at the defaults.
- Every limit is a setting (*VPC Flow Logs → Limits*, reasons shown next to each); reaching one is counted on the
  source, written to the event log once, and shown as a banner on the Flows page.
- Health: `ok`, `warning` (falling behind, late-delivery risk, parse errors, AWS skipped records, stale, a limit
  reached), `error` (the last poll failed: the AWS error code is shown, never AWS's message).

## 6. Troubleshooting (Test hints)

| Hint | Meaning |
|---|---|
| `s3_list_permission` / `s3_get_permission` | the role lacks `s3:ListBucket` (with the prefix condition) / `s3:GetObject` |
| `s3_bucket_policy` | cross-account bucket: its policy must name the role |
| `s3_expected_owner` | the bucket owner account id is wrong |
| `s3_bucket_region` | the bucket is in another region (shown) |
| `s3_no_objects` | nothing under `<prefix>AWSLogs/` — check the prefix; delivery starts minutes after creating the flow log |
| `s3_kms_decrypt` | SSE-KMS: allow `kms:Decrypt` on the key |
| `logs_permission`, `logs_group_name`, `logs_empty_window` | log-group permission, name / region, no events in the last hour |
| `format_unusable`, `format_fields`, `format_vpc_id` | the format lacks required fields / does not match the events / has no `vpc-id` |
| `describe_flow_logs_optional` | `ec2:DescribeFlowLogs` was refused: optional |
