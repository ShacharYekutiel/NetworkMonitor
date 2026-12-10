"""[1.10.0] part 2: VPC Flow Logs (architecture § 15.2, feature `aws_flow_logs`).

Read-only toward AWS: S3 (ListObjectsV2, GetObject), CloudWatch Logs (FilterLogEvents) and EC2
(DescribeFlowLogs) through the shared AWS connections; records are stored in the phase-3 flow
tables with a cloud exporter per (VPC, action) and an ENI as the interface."""
