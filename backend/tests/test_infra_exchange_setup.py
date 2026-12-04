"""[infra-S6] S6-04 the composite `wmi_method_read` entry `registry.exchange_setup` (architecture
§ IT.11.8; data-model § [infra-S6] Schema-2 additions): the four DWORD values of
`HKLM\\SOFTWARE\\Microsoft\\ExchangeServer\\v15\\Setup` in one row plus `version`; no args; the key
missing → `not_present`; access denied → `denied`. Against the WS-Man simulator's Exchange-server
overlays (tests/sim/winrm/exchange) per version, and the plain OS fixture (no Exchange)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest

from netmon.infra import kinds
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import wmi_method_read
from netmon.infra.winrm import catalog, session

REF = {"ref": "registry.exchange_setup"}


def test_fields_and_describe() -> None:
    vf = kinds.validate_query_fields("wmi_method_read", REF, "q")
    assert vf.fields == {"ref": "registry.exchange_setup", "args": {}}
    assert vf.row_fields == ("MsiProductMajor", "MsiProductMinor", "MsiBuildMajor",
                             "MsiBuildMinor", "version")  # fmt: skip
    with pytest.raises(kinds.KindFieldError, match="takes no args"):
        kinds.validate_query_fields(
            "wmi_method_read", {**REF, "args": {"key": catalog.ALLOWED_KEYS[0]}}, "q"
        )
    # the Setup key is read only by this composite: no other ref may name it
    assert catalog.EXCHANGE_SETUP_KEY not in catalog.ALLOWED_KEYS
    assert "registry.exchange_setup" in catalog.COMPOSITE_REFS
    assert "Exchange Server setup" in wmi_method_read.describe(vf.fields)
    assert catalog.EXCHANGE_SETUP_KEY in wmi_method_read.grant_text(vf.fields)["en"]
    assert catalog.EXCHANGE_SETUP_KEY in wmi_method_read.grant_text(vf.fields)["he"]


async def _session(sim: Any, profile: str = "nonadmin") -> session.WinrmSession:
    s = session.WinrmSession()
    secret = {"auth": "basic", "username": sim.username(profile), "password": sim.password,
              "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, "srv", sim.host), secret)
    return s


async def _read(sim: Any, profile: str = "nonadmin") -> Any:
    s = await _session(sim, profile)
    try:
        vf = kinds.validate_query_fields("wmi_method_read", REF, "q")
        q = ResolvedQuery(1, "exch_setup", "wmi_method_read", vf.fields, timeout_s=20)
        return await kinds.get("wmi_method_read").execute(s, q, ExecCtx())  # type: ignore[union-attr]
    finally:
        await s.close()


@pytest.mark.parametrize(
    ("server", "os_version", "version"),
    [
        ("QA-EXSE-01", "2025", "15.2.2562.17"),
        ("QA-EX19-01", "2022", "15.2.1748.10"),
        ("QA-EX16-01", "2016", "15.1.2507.6"),
    ],
)
async def test_against_the_simulator(
    winrm_sim_factory: Any, server: str, os_version: str, version: str
) -> None:
    sim = winrm_sim_factory(version=os_version, exchange=server)
    res = await _read(sim)
    assert res.status == "ok", res.message
    major, minor, build, rev = (int(x) for x in version.split("."))
    want = {"MsiProductMajor": major, "MsiProductMinor": minor, "MsiBuildMajor": build,
            "MsiBuildMinor": rev, "version": version}  # fmt: skip
    assert res.rows == [want]
    calls = [e for e in sim.log() if e.get("op") == "invoke"]
    assert {e["wmi_method"] for e in calls} == {"GetDWORDValue"} and len(calls) == 4


async def test_not_an_exchange_server(winrm_sim: Any) -> None:
    res = await _read(winrm_sim)
    assert res.status == "not_present" and res.rows == []
    assert res.message == "no Exchange Server setup key on this server"


async def test_access_denied(winrm_sim_factory: Any) -> None:
    sim = winrm_sim_factory(version="2025", exchange="QA-EXSE-01")
    res = await _read(sim, "no_wmi_acl")
    assert res.status == "denied"
