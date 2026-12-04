"""[infra-S7] S7-03 the composite `wmi_method_read` entry `registry.sharepoint_setup` (architecture
§ IT.12.4; data-model § [infra-S7] Schema-2 additions; NL-3, NL-4) and the `Win32_Product`
deny-list entry.

- Against the WS-Man simulator's SharePoint overlays (tests/sim/winrm/sharepoint, QA7's S7-Q0):
  SE / 2019 / 2016 servers read version, MinRole and the farm identity; the `Secure`-denied ACL
  profile gives the row with `farm_id: null` and `farm_id_note: unreadable` (query `ok`); the
  plain OS fixture (no `16.0` key) is `not_present`; the simulator's registry-read log never
  shows the `dsn` value, and no violation is recorded.
- Static: the catalog can address no value under `…\\Secure\\…` other than `ConfigDb\\Id`;
  `Win32_Product` is refused by every WMI kind and appears in no shipped template."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from netmon.infra import denylist, kinds
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import wmi_method_read
from netmon.infra.sharepoint import builds
from netmon.infra.winrm import catalog, session

REF = {"ref": "registry.sharepoint_setup"}
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "sim" / "winrm" / "sharepoint"))
import farm as F  # noqa: E402  (QA7's synthetic farm model: the expected values)

sys.path.pop(0)


def _server(name: str) -> Any:
    for f in F.FARMS:
        for s in f.servers:
            if s.name == name:
                return f, s
    raise KeyError(name)


# ---------------------------------------------------------------- static
def test_fields_and_describe() -> None:
    vf = kinds.validate_query_fields("wmi_method_read", REF, "q")
    assert vf.fields == {"ref": "registry.sharepoint_setup", "args": {}}
    assert vf.row_fields == (
        "version", "server_role", "farm_id", "farm_id_note", "present", "build_month",
    )  # fmt: skip
    with pytest.raises(kinds.KindFieldError, match="takes no args"):
        kinds.validate_query_fields("wmi_method_read", {**REF, "args": {"key": "x"}}, "q")
    assert "registry.sharepoint_setup" in catalog.COMPOSITE_REFS
    assert "farm identity" in wmi_method_read.describe(vf.fields)
    g = wmi_method_read.grant_text(vf.fields)
    assert catalog.SHAREPOINT_KEY in g["en"] and catalog.SHAREPOINT_KEY in g["he"]


def _addressed() -> list[tuple[str, str | None]]:
    """Every (key, value name) any catalog entry can make the client read."""
    out: list[tuple[str, str | None]] = [(k, None) for k in catalog.ALLOWED_KEYS]
    out += [(k, v) for k in catalog.ALLOWED_KEYS for v in catalog.ALLOWED_VALUES]
    out += [(k, v) for _f, _m, k, v, _s in catalog.PENDING_REBOOT_READS]
    out += [(catalog.EXCHANGE_SETUP_KEY, v) for v in catalog.EXCHANGE_SETUP_VALUES]
    out += [(k, v) for _f, k, v in catalog.SHAREPOINT_SETUP_READS]
    out += [(catalog.SHAREPOINT_KEY, None)]  # the EnumKey presence check
    return out


def test_catalog_addresses_nothing_under_secure_but_configdb_id() -> None:
    """NL-3: the `dsn` value (the connection string, maybe with a SQL password) can never be
    read — no catalog entry names any value under `…\\Secure\\…` other than `ConfigDb\\Id`, and
    no template ref can name a `Secure` key at all."""
    secure = [(k, v) for k, v in _addressed() if "\\secure" in k.lower()]
    assert secure == [(catalog.SHAREPOINT_KEY + "\\Secure\\ConfigDb", "Id")]
    assert all((v or "").lower() != "dsn" for _k, v in _addressed())
    for ref in catalog.REFS:
        args: dict[str, Any] = {"key": catalog.SHAREPOINT_KEY + "\\Secure\\ConfigDb"}
        if catalog.REFS[ref].takes_value:
            args["value"] = "dsn"
        with pytest.raises(kinds.KindFieldError, match="not in the catalog"):
            kinds.validate_query_fields("wmi_method_read", {"ref": ref, "args": args}, "q")


def test_win32_product_never_read() -> None:
    """NL-4: `Win32_Product` on the WMI class deny-list; every WMI kind refuses it; no shipped
    file names it."""
    assert denylist.wmi_class_denied("Win32_Product") and denylist.wmi_class_denied("win32_product")
    for kind, fields in (
        ("wmi_class", {"class": "Win32_Product", "properties": ["Name"]}),
        ("wmi_class", {"class": "WIN32_PRODUCT", "properties": ["Name"]}),
    ):
        with pytest.raises(kinds.KindFieldError, match="is never read"):
            kinds.validate_query_fields(kind, fields, "q")
    lib = REPO / "backend" / "netmon" / "templates" / "library"
    for p in lib.rglob("*"):
        if p.is_file():
            assert "win32_product" not in p.read_text(errors="replace").lower(), p


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("{6B4F0A1C-1111-2222-3333-444455556666}", "6b4f0a1c-1111-2222-3333-444455556666"),
        ("6b4f0a1c-1111-2222-3333-444455556666", "6b4f0a1c-1111-2222-3333-444455556666"),
        ("not a guid", None),
        ("6b4f0a1c111122223333444455556666", None),
        (None, None),
        (7, None),
    ],
)
def test_farm_guid(raw: Any, want: str | None) -> None:
    assert wmi_method_read.farm_guid(raw) == want


# ---------------------------------------------------------------- against the simulator
async def _read(sim: Any, profile: str = "nonadmin") -> Any:
    s = session.WinrmSession()
    secret = {"auth": "basic", "username": sim.username(profile), "password": sim.password,
              "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, "srv", sim.host), secret)
    try:
        vf = kinds.validate_query_fields("wmi_method_read", REF, "q")
        q = ResolvedQuery(1, "sp_setup", "wmi_method_read", vf.fields, timeout_s=20)
        return await kinds.get("wmi_method_read").execute(s, q, ExecCtx())  # type: ignore[union-attr]
    finally:
        await s.close()


def _no_dsn(sim: Any) -> None:
    reads = sim.registry_reads()
    assert reads and all((v or "").lower() != "dsn" for _k, v in reads), reads
    assert all("\\secure" not in k.lower() or v == "Id" for k, v in reads), reads
    assert sim.violations() == []


@pytest.mark.parametrize("server", ["QA-SPSE-01", "QA-SPSE-11", "QA-SP19-01", "QA-SP16-01"])
async def test_all_readable(winrm_sim_factory: Any, server: str) -> None:
    farm, srv = _server(server)
    sim = winrm_sim_factory(version=F.VERSIONS[farm.version]["os_fixture"], sharepoint=server)
    res = await _read(sim)
    assert res.status == "ok", res.message
    assert res.message is None
    assert res.rows == [
        {
            "present": 1,
            "version": F.VERSIONS[farm.version]["build"],
            "server_role": srv.role,
            "farm_id": farm.farm_id,
            "farm_id_note": None,
            "build_month": builds.build_month(F.VERSIONS[farm.version]["build"]),  # S7-04
        }
    ]
    _no_dsn(sim)


async def test_secure_denied_gives_null_farm_id(winrm_sim_factory: Any) -> None:
    farm, srv = _server("QA-SPSE-01")
    sim = winrm_sim_factory(
        version=F.VERSIONS[farm.version]["os_fixture"],
        sharepoint="QA-SPSE-01",
        sharepoint_acl="secure_denied",
    )
    res = await _read(sim)
    assert res.status == "ok" and res.message == "farm_id_unreadable"
    row = res.rows[0]
    assert row["farm_id"] is None and row["farm_id_note"] == "unreadable"
    assert row["version"] == F.VERSIONS[farm.version]["build"] and row["server_role"] == srv.role
    _no_dsn(sim)


async def test_not_a_sharepoint_server(winrm_sim: Any) -> None:
    res = await _read(winrm_sim)
    assert res.status == "not_present" and res.rows == []
    assert "16.0" in (res.message or "")
    assert winrm_sim.registry_reads() == [(F.SP_KEY, None)]  # only the presence check


async def test_access_denied(winrm_sim_factory: Any) -> None:
    sim = winrm_sim_factory(version="2025", sharepoint="QA-SPSE-01")
    res = await _read(sim, "no_wmi_acl")
    assert res.status == "denied"
