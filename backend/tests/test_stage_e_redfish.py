"""[1.11 stage E] Redfish (docs/design-1.11.md §13): GET only (any other method refused before a
byte is sent), links outside the service root refused, the DMTF standard resources and their
generic fallbacks, against the HTTPS Redfish mock (tests/sim/redfish/mock.py)."""

from __future__ import annotations

import importlib.util
import secrets
import shutil
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import redfish_get
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.redfish import client
from netmon.infra.redfish.client import MethodRefused, PathRefused, RedfishSession
from netmon.util import egress

MOCK = Path(__file__).resolve().parents[2] / "tests" / "sim" / "redfish" / "mock.py"


def _mock_mod() -> Any:
    spec = importlib.util.spec_from_file_location("redfish_mock", MOCK)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def loopback() -> Any:
    egress.configure(allow_loopback=True)
    yield
    egress.configure(allow_loopback=False)


@pytest.fixture(params=["legacy", "modern"])
def bmc(request: Any, tmp_path: Path, loopback: None) -> Any:
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not found (the Redfish mock makes a per-run certificate)")
    m = _mock_mod().RedfishMock(tmp_path, secrets.token_urlsafe(12), request.param, members=3)
    m.profile = request.param
    yield m
    m.stop()


def _secret(m: Any) -> dict[str, Any]:
    return {"username": m.user, "password": m.password, "verify_tls": True, "ca_pem": m.cert_pem}


async def _open(m: Any, ctx: ExecCtx | None = None) -> RedfishSession:
    s = RedfishSession()
    s.apply_ctx(ctx or ExecCtx())
    s.port = m.port
    await s.open(DeviceRef(1, "bmc-1", "127.0.0.1", "bmc"), _secret(m))
    return s


def _q(resource: str) -> ResolvedQuery:
    return ResolvedQuery(1, resource, "redfish_get", {"resource": resource})


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE", "HEAD", "get", "OPTIONS"])
async def test_every_method_but_get_is_refused_before_sending(method: str) -> None:
    s = RedfishSession()
    with pytest.raises(MethodRefused):
        await s.request(method, "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset")
    assert s.gets == 0


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/redfish/v1",
        "//evil.example/redfish/v1",
        "/redfish/v1/../../etc/passwd",
        "/api/cluster",
        "/redfish/v1/Systems?$expand=*",
        "redfish/v1",
        None,
    ],
)
def test_links_outside_the_service_root_are_refused(path: Any) -> None:
    with pytest.raises(PathRefused):
        client.check_path(path)


def test_paths_and_fragments() -> None:
    assert client.check_path("/redfish/v1/") == "/redfish/v1"
    assert (
        client.check_path("/redfish/v1/Chassis/1/Thermal#/Fans/0")
        == "/redfish/v1/Chassis/1/Thermal"
    )


def test_the_kind_takes_a_resource_name_only() -> None:
    assert redfish_get.validate_fields({"resource": "fans"}, "q").fields == {"resource": "fans"}
    for bad in ({"resource": "/redfish/v1/Systems"}, {"resource": "fans", "method": "POST"}, {}):
        with pytest.raises(KindFieldError):
            redfish_get.validate_fields(bad, "q")


# ------------------------------------------------------------------ against the mock
async def test_every_resource_reads_with_get_only(bmc: Any) -> None:
    s = await _open(bmc)
    try:
        got = {}
        for res in (
            "systems",
            "managers",
            "temperatures",
            "fans",
            "power_supplies",
            "power_control",
        ):
            r = await redfish_get.execute(s, _q(res), ExecCtx())
            assert r.status == "ok", (res, r.message)
            got[res] = r.rows
    finally:
        await s.close()
    assert {m for m, _p in bmc.requests} == {"GET"}
    assert all(p.startswith("/redfish/v1") for _m, p in bmc.requests)
    assert len(got["systems"]) == 3 and got["systems"][0]["health_rollup"] == "Warning"
    assert got["managers"][0]["firmware"] == "1.2.3"
    temps = {t["name"]: t for t in got["temperatures"]}
    fans = got["fans"]
    if bmc.profile == "legacy":
        assert temps["CPU1 Temp"]["reading"] == 54 and temps["CPU1 Temp"]["upper_critical"] == 95
        assert temps["Inlet Temp"]["health"] == "Warning"
        assert fans[0]["reading"] == 6000 and fans[0]["units"] == "RPM"
        assert [p["health"] for p in got["power_supplies"]] == ["OK", "Critical"]
        assert got["power_control"][0]["consumed_w"] == 230
    else:  # the generic fallbacks: Sensors, ThermalSubsystem, PowerSubsystem, EnvironmentMetrics
        assert list(temps) == ["CPU1 Temp"]  # the voltage sensor is not a temperature
        assert temps["CPU1 Temp"]["upper_warning"] == 85
        assert fans[0]["reading"] == 40 and fans[0]["units"] == "Percent"
        assert got["power_supplies"][0]["capacity_w"] == 1100
        assert got["power_control"][0]["consumed_w"] == 315


async def test_the_member_bound_is_the_setting(bmc: Any) -> None:
    s = await _open(bmc)
    try:
        r = await redfish_get.execute(s, _q("systems"), ExecCtx(redfish_max_members=2))
    finally:
        await s.close()
    assert len(r.rows) == 2 and r.skipped == 1


async def test_a_wrong_password_is_denied(bmc: Any) -> None:
    s = RedfishSession()
    s.port = bmc.port
    await s.open(DeviceRef(1, "bmc-1", "127.0.0.1", "bmc"), {**_secret(bmc), "password": "not-it"})
    try:
        r = await redfish_get.execute(s, _q("systems"), ExecCtx())
    finally:
        await s.close()
    assert r.status == "denied" and s.auth_failed
    assert bmc.password not in (r.message or "")


async def test_an_untrusted_certificate_never_receives_the_login(bmc: Any) -> None:
    s = RedfishSession()
    s.port = bmc.port
    sec = {**_secret(bmc), "ca_pem": None}
    await s.open(DeviceRef(1, "bmc-1", "127.0.0.1", "bmc"), sec)
    try:
        r = await redfish_get.execute(s, _q("systems"), ExecCtx())
    finally:
        await s.close()
    assert r.status == "error"
    assert bmc.requests == []  # the TLS check failed before any HTTP request
