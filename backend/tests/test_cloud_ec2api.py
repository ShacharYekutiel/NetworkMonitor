"""[1.10] EC2 query-protocol reader (netmon.cloud.ec2api) against a stub sender."""

from __future__ import annotations

import pytest

from netmon.cloud import ec2api as E
from netmon.cloud import project as P

NS = 'xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"'


def _vpcs_page(ids, token=None):
    items = "".join(
        f"<item><vpcId>{i}</vpcId><state>available</state><cidrBlock>10.{n}.0.0/16</cidrBlock>"
        f"<cidrBlockAssociationSet><item><cidrBlock>10.{n}.0.0/16</cidrBlock>"
        f"<cidrBlockState><state>associated</state></cidrBlockState></item></cidrBlockAssociationSet>"
        f"<isDefault>false</isDefault><tagSet><item><key>Name</key><value>v{n}</value></item></tagSet></item>"
        for n, i in enumerate(ids)
    )
    nt = f"<nextToken>{token}</nextToken>" if token else ""
    return (
        f"<DescribeVpcsResponse {NS}><requestId>r</requestId>"
        f"<vpcSet>{items}</vpcSet>{nt}</DescribeVpcsResponse>"
    )


class Stub:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def __call__(self, action, params):
        self.calls.append((action, dict(params)))
        status, body = self.answers.pop(0)
        return status, body.encode()


async def _nosleep(_s):
    return None


def _err(code, status=400):
    return status, (
        f"<Response><Errors><Error><Code>{code}</Code>"
        "<Message>encoded secret-ish text</Message></Error>"
        f"</Errors><RequestID>x</RequestID></Response>"
    )


async def test_pages_followed_to_the_end_with_tokens_and_max_results():
    stub = Stub([(200, _vpcs_page(["vpc-1", "vpc-2"], "t1")), (200, _vpcs_page(["vpc-3"]))])
    res = await E.describe_all(stub, P.BY_TYPE["vpc"])
    assert [i["vpcId"] for i in res.items] == ["vpc-1", "vpc-2", "vpc-3"]
    assert (res.pages, res.truncated) == (2, False)
    assert stub.calls[0] == (
        "DescribeVpcs",
        {"Action": "DescribeVpcs", "Version": E.API_VERSION, "MaxResults": "1000"},
    )
    assert stub.calls[1][1]["NextToken"] == "t1"
    row = P.project("vpc", res.items[0])
    assert (row.resource_id, row.name, row.cidrs) == ("vpc-1", "v0", ("10.0.0.0/16",))


async def test_page_cap_is_a_setting_and_marks_truncated():
    stub = Stub([(200, _vpcs_page(["vpc-1"], "t1")), (200, _vpcs_page(["vpc-2"], "t2"))])
    res = await E.describe_all(stub, P.BY_TYPE["vpc"], max_pages=2)
    assert (len(res.items), res.truncated) == (2, True)
    stub = Stub(
        [(200, _vpcs_page(["a"], "t1")), (200, _vpcs_page(["b"], "t2")), (200, _vpcs_page(["c"]))]
    )
    res = await E.describe_all(stub, P.BY_TYPE["vpc"], max_pages=0)  # 0 = no limit
    assert (len(res.items), res.truncated) == (3, False)


async def test_instances_flattened_from_reservations():
    body = (
        f"<DescribeInstancesResponse {NS}><reservationSet>"
        "<item><reservationId>r-1</reservationId><instancesSet>"
        "<item><instanceId>i-1</instanceId><instanceState><code>16</code><name>running</name></instanceState>"
        "<networkInterfaceSet><item><networkInterfaceId>eni-1</networkInterfaceId></item></networkInterfaceSet>"
        "</item><item><instanceId>i-2</instanceId></item></instancesSet></item>"
        "<item><reservationId>r-2</reservationId><instancesSet><item><instanceId>i-3</instanceId></item>"
        "</instancesSet></item></reservationSet></DescribeInstancesResponse>"
    )
    res = await E.describe_all(Stub([(200, body)]), P.BY_TYPE["instance"])
    assert [i["instanceId"] for i in res.items] == ["i-1", "i-2", "i-3"]
    assert P.project("instance", res.items[0]).data["eni_ids"] == ["eni-1"]


async def test_empty_set_and_non_set_list_containers():
    body = (
        f"<DescribeSecurityGroupsResponse {NS}><securityGroupInfo/>"
        "</DescribeSecurityGroupsResponse>"
    )
    assert (await E.describe_all(Stub([(200, body)]), P.BY_TYPE["security_group"])).items == []
    body = (
        f"<DescribeTransitGatewayAttachmentsResponse {NS}><transitGatewayAttachments>"
        "<item><transitGatewayAttachmentId>tgw-attach-1</transitGatewayAttachmentId></item>"
        "</transitGatewayAttachments></DescribeTransitGatewayAttachmentsResponse>"
    )
    res = await E.describe_all(Stub([(200, body)]), P.BY_TYPE["tgw_attachment"])
    assert res.items == [{"transitGatewayAttachmentId": "tgw-attach-1"}]


async def test_access_error_keeps_code_only():
    with pytest.raises(E.Ec2Error) as ei:
        await E.describe_all(Stub([_err("UnauthorizedOperation", 403)]), P.BY_TYPE["nat_gateway"])
    e = ei.value
    assert (e.action, e.code, e.kind, e.status) == (
        "DescribeNatGateways",
        "UnauthorizedOperation",
        "access",
        403,
    )
    assert "secret-ish" not in str(e)


async def test_throttle_retried_with_backoff_then_gives_up():
    slept = []

    async def sleep(s):
        slept.append(s)

    stub = Stub(
        [
            _err("RequestLimitExceeded", 503),
            _err("RequestLimitExceeded", 503),
            (200, _vpcs_page(["vpc-1"])),
        ]
    )
    res = await E.describe_all(stub, P.BY_TYPE["vpc"], retries=3, backoff_s=0.5, sleep=sleep)
    assert [i["vpcId"] for i in res.items] == ["vpc-1"] and slept == [0.5, 1.0]
    stub = Stub([_err("Throttling")] * 2)
    with pytest.raises(E.Ec2Error) as ei:
        await E.describe_all(stub, P.BY_TYPE["vpc"], retries=1, sleep=_nosleep)
    assert ei.value.kind == "throttle"


async def test_enabled_regions():
    body = (
        f"<DescribeRegionsResponse {NS}><regionInfo>"
        "<item><regionName>us-east-1</regionName><regionEndpoint>ec2.us-east-1.amazonaws.com</regionEndpoint></item>"
        "<item><regionName>eu-west-1</regionName></item></regionInfo></DescribeRegionsResponse>"
    )
    stub = Stub([(200, body)])
    assert await E.enabled_regions(stub) == ["eu-west-1", "us-east-1"]
    assert "AllRegions" not in stub.calls[0][1]


@pytest.mark.parametrize(
    "raw",
    [
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>',
        "<x><y></x>",
        None,
    ],
)
def test_hostile_or_broken_xml_refused(raw):
    with pytest.raises(E.XmlError):
        E.parse(raw)


def test_size_cap_and_unlimited():
    with pytest.raises(E.XmlError):
        E.parse("<x>" + "a" * 100 + "</x>", max_bytes=50)
    assert E.parse("<x>" + "a" * 100 + "</x>", max_bytes=0).tag == "x"


def test_every_registry_call_is_read_only():
    for spec in P.TYPES:
        verb = spec.action.split(":", 1)[1]
        assert verb.startswith("Describe"), spec.action
