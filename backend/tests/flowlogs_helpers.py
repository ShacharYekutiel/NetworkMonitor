"""[1.10.0] part 2: shared helpers of the VPC Flow Logs tests — the AWS stubs mounted on the
shared mock app (`tests/sim/aws/mock_s3.py`, `mock_logs.py`, `mock_ec2_flowlogs.py`), an
access-key connection whose STS / S3 / logs / EC2 endpoints point at the mock, sources over
the API and direct polls."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.p4_aws import AKID, SECRET, env_setup, start_mock  # noqa: F401  (re-exported)

SIM_AWS = Path(__file__).resolve().parents[2] / "tests" / "sim" / "aws"
if str(SIM_AWS) not in sys.path:
    sys.path.insert(0, str(SIM_AWS))

import mock_logs  # noqa: E402
import mock_s3  # noqa: E402
from flowlogs import build  # noqa: E402, F401  (re-exported to the tests)

REGION = "eu-west-1"
OWNER = "111122223333"  # the static key's account in the mock
ACCT = "123456789010"
BUCKET = "example-flow-logs"
FL = "fl-0123456789abcdef0"
A, B = "eni-0aaaaaaaaaaaaaaaa", "eni-0bbbbbbbbbbbbbbbb"
LOG_GROUP = "/aws/vpc/flowlogs"


def overrides(mock: Any) -> list[dict[str, str]]:
    out = [
        {"service": "sts", "region": "us-east-1", "url": mock.url},
        {"service": "rolesanywhere", "region": "us-east-1", "url": mock.url},
    ]
    out += [{"service": s, "region": REGION, "url": mock.url} for s in ("s3", "logs", "ec2")]
    return out


async def feats(c: httpx.AsyncClient, **kw: bool) -> None:
    r = await c.put("/api/settings", json={f"feature_{k}_enabled": v for k, v in kw.items()})
    assert r.status_code == 200, r.text


async def connection(c: httpx.AsyncClient, mock: Any) -> dict[str, Any]:
    r = await c.post(
        "/api/cloud/connections",
        json={
            "name": "Keys",
            "auth_mode": "access_key",
            "region": "us-east-1",
            "proxy_mode": "direct",
            "endpoint_overrides": overrides(mock),
            "access_key_id": AKID,
            "secret_access_key": SECRET,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def bucket(mock: Any, *, owner: str = OWNER, principals: list[str] | None = None) -> None:
    mock.state.s3["buckets"][BUCKET] = {
        "owner": owner,
        "region": REGION,
        "principals": principals,
        "objects": {},
    }


def put(mock: Any, key: str, body: bytes, **kw: Any) -> None:
    mock_s3.put_object(mock.state, BUCKET, key, body, **kw)


def group(mock: Any, name: str = LOG_GROUP) -> None:
    mock.state.logs["groups"][name] = {"region": REGION, "account": OWNER, "events": []}


def events(mock: Any, evs: list[dict[str, Any]], name: str = LOG_GROUP) -> None:
    mock_logs.add_events(mock.state, name, evs)


def reset_aws(mock: Any) -> None:
    import mock_ec2_flowlogs

    mock.state.s3 = mock_s3.default_config()
    mock.state.logs = mock_logs.default_config()
    mock.state.ec2 = mock_ec2_flowlogs.default_config()


S3_SOURCE = {
    "name": "central-logs",
    "destination": "s3",
    "region": REGION,
    "bucket": BUCKET,
    "bucket_owner": OWNER,
    "prefix": "central/",
    "layout": "auto",
    "lookback_h": 6,
}
CWL_SOURCE = {"name": "prod-cwl", "destination": "cwl", "region": REGION, "log_group": LOG_GROUP}


async def insert_source(rt: Any, **fields: Any) -> int:
    """A source row written directly (the API path is tested in test_flowlogs_api.py)."""
    from netmon.aws.flowlogs import sources as srcs

    src = srcs.merged(None, {**S3_SOURCE, "enabled": True, **fields})
    async with rt.sessionmaker() as s:
        sid = await srcs.insert(s, src)
        await s.commit()
    return sid


async def poll(rt: Any, sid: int) -> dict[str, Any]:
    out = await rt.flowlogs.poll_source(sid)
    assert out is not None
    return out


async def source(rt: Any, sid: int) -> dict[str, Any]:
    from netmon.aws.flowlogs import sources as srcs

    async with rt.sessionmaker() as s:
        row = await srcs.get_row(s, sid)
    assert row is not None
    return row


async def scalar(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text(sql), p)).scalar()


async def rows(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), p)).all())


async def execute(rt: Any, sql: str, **p: Any) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(text(sql), p)
        await s.commit()


async def totals(rt: Any) -> dict[str, int]:
    """Sum of bytes per 1-minute table over the cloud exporters."""
    out = {}
    for t in ("flow_if_1m", "flow_app_1m", "flow_host_1m", "flow_conv_1m"):
        out[t] = int(
            await scalar(
                rt,
                f"SELECT coalesce(sum(bytes), 0) FROM {t} WHERE exporter_id IN "  # noqa: S608
                "(SELECT id FROM flow_exporters WHERE kind <> 'device')",
            )
            or 0
        )
    return out


def gets(mock: Any) -> list[dict[str, Any]]:
    return [e for e in mock.state.log if e.get("op") == "s3_get_object"]


def forbidden(mock: Any) -> list[dict[str, Any]]:
    return [e for e in mock.state.log if e.get("forbidden")]


@pytest.fixture(scope="module")
def fl_mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


@pytest.fixture
async def fl_env(
    rt: Any, admin: httpx.AsyncClient, fl_mock: Any, monkeypatch: pytest.MonkeyPatch
) -> Any:
    mock = fl_mock
    await env_setup(rt, mock, monkeypatch)
    reset_aws(mock)
    rt.flowlogs.autopoll = False
    rt.flowlogs.fail_after_write = None
    conn = await connection(admin, mock)
    bucket(mock)
    yield {"conn": conn, "mock": mock}
    rt.flowlogs.autopoll = True
    rt.flowlogs.fail_after_write = None
