"""[4] The IAM policies a connection (and one hop) needs, rendered from the stored values
(architecture § 15.1.6; the same JSON as `deploy/production/aws/render-policies.py` of PR 4-0b).
Pure.

[1.11 stage I] The one IAM policy generator of the AWS provider (docs/design-1.11.md §10, dup "two
IAM policy generators → one per provider"): the connection's policies (`render`), a traffic
source's (`render_traffic_source`, 1.10's `netmon.aws.flowlogs.policies`) and the inventory's
(`inventory_policy`, 1.10's `netmon.cloud.testacct.expected_policy`), served by one endpoint,
`POST /api/cloud/policy` with `for` = `connection` | `traffic_source` | `inventory`
(`render_for`). The rendered traffic actions equal `FLOWLOG_OPERATIONS` minus the credential calls
and the inventory actions equal `project.required_actions()` (both tested)."""

from __future__ import annotations

from typing import Any

from netmon.aws.sts import account_of, role_arn_of_session

VERSION = "2012-10-17"


def base_trust_policy(
    trust_anchor_arn: str, cert_cn: str | None, issuer_cn: str | None
) -> dict[str, Any]:
    """Trust policy of the Roles Anywhere (base) role: `aws:SourceArn` = the trust anchor ARN
    (once), the certificate's subject CN and issuer CN as principal tags."""
    cond: dict[str, Any] = {"ArnEquals": {"aws:SourceArn": trust_anchor_arn}}
    tags = {}
    if cert_cn:
        tags["aws:PrincipalTag/x509Subject/CN"] = cert_cn
    if issuer_cn:
        tags["aws:PrincipalTag/x509Issuer/CN"] = issuer_cn
    if tags:
        cond["StringEquals"] = tags
    return {
        "Version": VERSION,
        "Statement": [
            {
                "Sid": "NetMonitorRolesAnywhere",
                "Effect": "Allow",
                "Principal": {"Service": "rolesanywhere.amazonaws.com"},
                "Action": ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"],
                "Condition": cond,
            }
        ],
    }


def hop_caller_policy(role_arn: str, *, roles_anywhere_base: bool) -> dict[str, Any]:
    """Permissions the base identity needs for the hop (`sts:SetSourceIdentity` too when Roles
    Anywhere set a source identity)."""
    actions = ["sts:AssumeRole"] + (["sts:SetSourceIdentity"] if roles_anywhere_base else [])
    return {
        "Version": VERSION,
        "Statement": [
            {"Sid": "NetMonitorHop", "Effect": "Allow", "Action": actions, "Resource": role_arn}
        ],
    }


def hop_trust_policy(
    base_principal: str, external_id: str | None, source_identity: str | None
) -> dict[str, Any]:
    """Trust policy of the target role: principal = the base role (not its session), the
    ExternalId and the inherited source identity. No `sts:TagSession` (§ 15.1.2 fact 5)."""
    actions = ["sts:AssumeRole"] + (["sts:SetSourceIdentity"] if source_identity else [])
    cond: dict[str, Any] = {}
    eq: dict[str, Any] = {}
    if external_id:
        eq["sts:ExternalId"] = external_id
    if source_identity:
        eq["aws:SourceIdentity"] = source_identity
    if eq:
        cond["StringEquals"] = eq
    stmt: dict[str, Any] = {
        "Sid": "NetMonitorFromBase",
        "Effect": "Allow",
        "Principal": {"AWS": base_principal},
        "Action": actions,
    }
    if cond:
        stmt["Condition"] = cond
    return {"Version": VERSION, "Statement": [stmt]}


def render(
    v: dict[str, Any],
    cert: dict[str, str | None],
    *,
    role_arn: str | None = None,
    external_id: str | None = None,
) -> dict[str, Any]:
    """`{"base_trust_policy", "hop_caller_policy", "hop_trust_policy", "notes"}` for the
    connection view `v`; `cert` = `connections.cert_values` (cert_cn, issuer_cn,
    source_identity). Parts whose values are missing are null and `notes` says why."""
    notes: list[str] = []
    ra = v.get("auth_mode") == "roles_anywhere"
    base_trust = None
    if ra:
        ta = v.get("ra_trust_anchor_arn")
        if not ta:
            notes.append("base_trust_policy: the trust anchor ARN is not set")
        else:
            if not cert.get("cert_cn"):
                notes.append(
                    "base_trust_policy: no certificate uploaded (the CN condition is left out)"
                )
            base_trust = base_trust_policy(ta, cert.get("cert_cn"), cert.get("issuer_cn"))
    else:
        notes.append("base_trust_policy: only for a Roles Anywhere connection")
    caller = trust = None
    if role_arn:
        if ra:
            principal = v.get("ra_role_arn")
        else:
            last = v.get("_last_test") or {}
            principal = role_arn_of_session(last.get("arn"))
        caller = hop_caller_policy(role_arn, roles_anywhere_base=ra)
        if not principal:
            notes.append(
                "hop_trust_policy: the base identity's ARN is unknown; "
                "run the connection Test first"
            )
        else:
            src = cert.get("source_identity") if ra else None
            if ra and not src:
                notes.append("hop_trust_policy: no certificate, so the source identity is unknown")
            trust = hop_trust_policy(principal, external_id, src)
        if not external_id:
            notes.append(
                "hop_trust_policy: no ExternalId (recommended against the confused deputy)"
            )
    return {
        "base_trust_policy": base_trust,
        "hop_caller_policy": caller,
        "hop_trust_policy": trust,
        "notes": notes,
    }


# ================================================================ traffic source (1.10 part 2)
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


def render_traffic_source(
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
        hop = render(view, cert, role_arn=hop_role, external_id=access.get("external_id"))
        caller, trust = hop["hop_caller_policy"], hop["hop_trust_policy"]
        notes += [n for n in hop["notes"] if not n.startswith("base_trust_policy")]
    return {
        "reader_policy": reader_policy(src, account),
        "bucket_policy": bucket,
        "hop_caller_policy": caller,
        "hop_trust_policy": trust,
        "notes": notes,
    }


# ================================================================ inventory
def inventory_policy() -> dict[str, Any]:
    """The identity policy the inventory needs: exactly `project.required_actions()` (the
    registry and this policy are kept equal by a test). Describe* calls take no resource ARN."""
    from netmon.cloud import project

    return {
        "Version": VERSION,
        "Statement": [
            {
                "Sid": "NetworkMonitorInventoryReadOnly",
                "Effect": "Allow",
                "Action": project.required_actions(),
                "Resource": "*",
            }
        ],
    }


TARGETS = ("connection", "traffic_source", "inventory")
