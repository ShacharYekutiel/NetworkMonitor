"""[1.10.0] part 2: the expected IAM policies of a flow-log source (architecture § 15.2.13).
Pure. The rendered actions equal `FLOWLOG_OPERATIONS` minus the credential calls (tested)."""

from __future__ import annotations

from typing import Any

from netmon.aws import policies as conn_policies
from netmon.aws.sts import account_of, role_arn_of_session

VERSION = "2012-10-17"
FORMAT_SID = "NetMonitorFlowLogsFormat"


def _s3_statements(bucket: str, prefix: str) -> list[dict[str, Any]]:
    return [
        {
            "Sid": "NetMonitorFlowLogsList",
            "Effect": "Allow",
            "Action": "s3:ListBucket",
            "Resource": f"arn:aws:s3:::{bucket}",
            "Condition": {"StringLike": {"s3:prefix": [f"{prefix}AWSLogs/*"]}},
        },
        {
            "Sid": "NetMonitorFlowLogsRead",
            "Effect": "Allow",
            "Action": "s3:GetObject",
            "Resource": f"arn:aws:s3:::{bucket}/{prefix}AWSLogs/*",
        },
    ]


def _format_statement() -> dict[str, Any]:
    return {"Sid": FORMAT_SID, "Effect": "Allow", "Action": "ec2:DescribeFlowLogs", "Resource": "*"}


def log_group_arn(region: str, account: str, log_group: str) -> str:
    if log_group.startswith("arn:"):
        return log_group if log_group.endswith(":*") else f"{log_group}:*"
    return f"arn:aws:logs:{region}:{account}:log-group:{log_group}:*"


def log_group_account(log_group: str) -> str | None:
    return account_of(log_group) if log_group.startswith("arn:") else None


def reader_policy(src: dict[str, Any], account: str | None) -> dict[str, Any]:
    if src["destination"] == "s3":
        stmts = _s3_statements(src["bucket"], src.get("prefix") or "")
        stmts.append(_format_statement())
        if src.get("kms_key_arn"):
            stmts.append(
                {
                    "Sid": "NetMonitorFlowLogsKms",
                    "Effect": "Allow",
                    "Action": "kms:Decrypt",
                    "Resource": src["kms_key_arn"],
                }
            )
    else:
        acct = log_group_account(src["log_group"]) or account or "<account>"
        stmts = [
            {
                "Sid": "NetMonitorFlowLogsFilter",
                "Effect": "Allow",
                "Action": "logs:FilterLogEvents",
                "Resource": log_group_arn(src["region"], acct, src["log_group"]),
            },
            _format_statement(),
        ]
    return {"Version": VERSION, "Statement": stmts}


def bucket_policy(src: dict[str, Any], reader_arn: str) -> dict[str, Any]:
    stmts = _s3_statements(src["bucket"], src.get("prefix") or "")
    for st in stmts:
        st["Principal"] = {"AWS": reader_arn}
    return {"Version": VERSION, "Statement": stmts}


def actions(policy: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for st in policy.get("Statement", []):
        a = st.get("Action")
        out.update([a] if isinstance(a, str) else list(a or []))
    return out


def render(
    src: dict[str, Any],
    view: dict[str, Any] | None,
    cert: dict[str, str | None],
    *,
    reader_arn: str | None = None,
    reader_account: str | None = None,
) -> dict[str, Any]:
    """`{"reader_policy", "bucket_policy", "hop_caller_policy", "hop_trust_policy", "notes"}`.
    `reader_arn` / `reader_account`: the identity of the source's last Test (the hop role, or
    the base identity with access `direct`)."""
    notes = [f"reader_policy: the {FORMAT_SID} statement is optional (ec2:DescribeFlowLogs)"]
    access = src.get("access") or {"mode": "direct"}
    hop_role = access.get("role_arn") if access.get("mode") != "direct" else None
    reader = role_arn_of_session(reader_arn) if reader_arn else None
    if hop_role:
        reader = hop_role
        reader_account = account_of(hop_role)
    account = reader_account or account_of(reader)
    bucket = None
    if src["destination"] == "s3":
        if account is None:
            notes.append("bucket_policy: run the Test first to know the reader's role ARN")
        elif account == src.get("bucket_owner"):
            notes.append("bucket_policy: the bucket owner equals the reader's account")
        elif reader is None:
            notes.append("bucket_policy: run the Test first to know the reader's role ARN")
        else:
            bucket = bucket_policy(src, reader)
        if not src.get("kms_key_arn"):
            notes.append("reader_policy: add kms:Decrypt when the bucket uses a KMS key")
    elif log_group_account(src["log_group"]) is None and account is None:
        notes.append("reader_policy: run the Test first to know the log group's account")
    caller = trust = None
    if view is not None and hop_role:
        hop = conn_policies.render(
            view, cert, role_arn=hop_role, external_id=access.get("external_id")
        )
        caller, trust = hop["hop_caller_policy"], hop["hop_trust_policy"]
        notes += [n for n in hop["notes"] if not n.startswith("base_trust_policy")]
    return {
        "reader_policy": reader_policy(src, account),
        "bucket_policy": bucket,
        "hop_caller_policy": caller,
        "hop_trust_policy": trust,
        "notes": notes,
    }
