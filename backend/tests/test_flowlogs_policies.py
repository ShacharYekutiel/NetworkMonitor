"""[1.10.0] part 2: the expected IAM policies (architecture § 15.2.13). The rendered actions
equal the flow-log clients' operation allowlist minus the credential calls."""

from __future__ import annotations

from netmon.aws import policies as pol
from netmon.aws import transport as tp

S3 = {
    "destination": "s3",
    "bucket": "example-flow-logs",
    "prefix": "central/",
    "bucket_owner": "123456789010",
    "region": "eu-west-1",
    "access": {"mode": "direct"},
}
CWL = {
    "destination": "cwl",
    "log_group": "/aws/vpc/flowlogs",
    "region": "eu-west-1",
    "access": {"mode": "direct"},
}
OP_ACTIONS = {
    "s3:ListObjectsV2": "s3:ListBucket",
    "s3:GetObject": "s3:GetObject",
    "logs:FilterLogEvents": "logs:FilterLogEvents",
    "ec2:DescribeFlowLogs": "ec2:DescribeFlowLogs",
}


def test_s3_vector() -> None:
    out = pol.render_traffic_source(S3, None, {}, reader_account="123456789010")
    st = {s["Sid"]: s for s in out["reader_policy"]["Statement"]}
    assert st["NetMonitorFlowLogsList"]["Resource"] == "arn:aws:s3:::example-flow-logs"
    assert st["NetMonitorFlowLogsList"]["Condition"] == {
        "StringLike": {"s3:prefix": ["central/AWSLogs/*"]}
    }
    assert (
        st["NetMonitorFlowLogsRead"]["Resource"]
        == "arn:aws:s3:::example-flow-logs/central/AWSLogs/*"
    )
    assert st["NetMonitorFlowLogsFormat"] == {
        "Sid": "NetMonitorFlowLogsFormat",
        "Effect": "Allow",
        "Action": "ec2:DescribeFlowLogs",
        "Resource": "*",
    }
    assert out["bucket_policy"] is None
    assert any("bucket owner equals" in n for n in out["notes"])
    empty = pol.render_traffic_source({**S3, "prefix": ""}, None, {})
    assert {s["Sid"]: s for s in empty["reader_policy"]["Statement"]}["NetMonitorFlowLogsRead"][
        "Resource"
    ] == "arn:aws:s3:::example-flow-logs/AWSLogs/*"


def test_cross_account_bucket_policy_and_kms() -> None:
    role = "arn:aws:iam::444455556666:role/netmon-flowlogs-reader"
    out = pol.render_traffic_source(
        {
            **S3,
            "kms_key_arn": "arn:aws:kms:eu-west-1:123456789010:key/abc",
            "access": {"mode": "assume_role", "role_arn": role},
        },
        None,
        {},
    )
    assert out["bucket_policy"]["Statement"][0]["Principal"] == {"AWS": role}
    assert "kms:Decrypt" in pol.actions(out["reader_policy"])


def test_cwl_vector() -> None:
    out = pol.render_traffic_source(CWL, None, {}, reader_account="123456789010")
    st = out["reader_policy"]["Statement"][0]
    assert st["Resource"] == "arn:aws:logs:eu-west-1:123456789010:log-group:/aws/vpc/flowlogs:*"


def test_actions_equal_the_allowlist() -> None:
    rendered = pol.actions(
        pol.render_traffic_source(S3, None, {}, reader_account="1" * 12)["reader_policy"]
    ) | pol.actions(
        pol.render_traffic_source(CWL, None, {}, reader_account="1" * 12)["reader_policy"]
    )
    allowed = {OP_ACTIONS[o] for o in tp.FLOWLOG_OPERATIONS - tp.CREDENTIAL_OPERATIONS}
    assert rendered == allowed
    assert set(OP_ACTIONS) == set(tp.FLOWLOG_OPERATIONS - tp.CREDENTIAL_OPERATIONS)
