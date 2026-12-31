"""[infra-S3] S3-06 settings keys (data-model § [infra-S3] Settings keys): registry = contract,
reasons, defaults, ranges and strict parsing through `PUT /api/settings`, the automatic
`infra_collect_threads_winrm` in `settings_automatic`, the protections; the runtime fills every
S2 / S3 `ExecCtx` field from its setting and sizes the WinRM auth threads; the feature gate; the
`capabilities` of `GET /api/infra/kinds` (platform and identity look-ups stubbed)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.api.errors import ApiError
from netmon.infra import servers
from netmon.infra.servers import capabilities as caps
from tests.conftest import requires_db

LIMITS_CONTRACT = {  # key: (default (None = automatic), minimum, maximum)
    "infra_collect_threads_winrm": (None, 1, 64),
    "infra_winrm_max_envelope_bytes": (512_000, 153_600, 8_388_608),
    "infra_winrm_max_elements": (100, 1, 10_000),
    "infra_winrm_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_eventlog_lookback_s": (900, 60, 86_400),
    "infra_winrm_perf_timeout_s": (60, 10, 120),  # [win-preview] the perf provider's cold start
    "infra_ad_import_page_size": (500, 50, 5000),
    "infra_ad_import_max": (5000, 1, 1_000_000),  # lead: the minimum is the admin's choice
    "infra_param_list_max_items": (64, 1, 10_000),  # [infra-S3] S3-12
    "infra_cluster_node_retry_s": (300, 60, 86_400),  # [infra-S4] S4-05
    # [1.11 stage E] the Linux / Redfish / IPMI collectors (docs/design-1.11.md §13.5)
    "infra_ssh_connect_timeout_s": (15, 1, 600),
    "infra_ssh_command_timeout_s": (30, 1, 3600),
    "infra_redfish_timeout_s": (15, 1, 600),
    "infra_redfish_max_members": (256, 1, 100_000),
    "infra_ipmi_timeout_s": (10, 1, 600),
    "infra_ipmi_retries": (1, 0, 10),
    "infra_ipmi_max_processes": (4, 1, 256),
}
# [1.11 stage D] infra_winrm_https_only / infra_winrm_block_excess_privileges are merged into
# infra_encrypted_transport_only / infra_block_excess_privileges (test_fewer_toggles_api)
FLAGS_CONTRACT = {
    "infra_ntlm_allowed": False,
}
MERGED_REASONS = {"infra_winrm_https_only", "infra_winrm_block_excess_privileges"}
OTHER_CONTRACT = {"infra_ipmi_backend": "auto"}  # [1.11] auto | ipmitool | pyghmi


def _threads() -> int:
    return min(8, max(2, os.cpu_count() or 1))


def test_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert {k: v[1:] for k, v in s.SERVERS_LIMITS.items()} == {
        k: v[1:] for k, v in LIMITS_CONTRACT.items()
    }
    assert s.SERVERS_FLAGS == FLAGS_CONTRACT
    assert s.SERVERS_OTHER == OTHER_CONTRACT
    assert s.IPMI_BACKENDS == ("auto", "ipmitool", "pyghmi")
    assert "infra_collect_threads_winrm" in s.ADAPTIVE_KEYS
    assert s.ADAPTIVE["infra_collect_threads_winrm"]() == _threads()
    assert set(s.SERVERS_REASONS) == (
        set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT) | set(OTHER_CONTRACT) | MERGED_REASONS
    )
    assert all(20 < len(r) <= 160 for r in s.SERVERS_REASONS.values())
    for other in (s.INFRA_LIMITS, s.VSPHERE_LIMITS, s.STORAGE_LIMITS):
        assert not set(other) & set(LIMITS_CONTRACT)


@requires_db
async def test_defaults_and_automatic(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert got[key] == (_threads() if default is None else default), key
    for key, default in FLAGS_CONTRACT.items():
        assert got[key] is default, key
    for key, default in OTHER_CONTRACT.items():
        assert got[key] == default, key
    assert got["settings_automatic"]["infra_collect_threads_winrm"] == {
        "value": _threads(),
        "active": True,
    }


@requires_db
@pytest.mark.parametrize("key", sorted(LIMITS_CONTRACT))
async def test_limit_ranges(admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = LIMITS_CONTRACT[key]
    for good in (lo, hi):
        r = await admin.put("/api/settings", json={key: good})
        assert r.status_code == 200, (key, good, r.text)
    for bad in (lo - 1, hi + 1, "5", True, 1.5):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad, r.text)
        assert r.json()["error"]["details"][0]["loc"][:2] == ["body", key]
    r = await admin.put("/api/settings", json={key: None})
    assert r.status_code == 200
    if default is None:  # null -> automatic again
        assert r.json()[key] == _threads()
    else:
        assert r.json()[key] == hi
        await admin.put("/api/settings", json={key: default})


@requires_db
@pytest.mark.parametrize("key", sorted(FLAGS_CONTRACT))
async def test_protections_strict(admin: httpx.AsyncClient, key: str) -> None:
    for bad in (1, 0, "true"):
        assert (await admin.put("/api/settings", json={key: bad})).status_code == 422
    flipped = not FLAGS_CONTRACT[key]
    r = await admin.put("/api/settings", json={key: flipped})
    assert r.status_code == 200 and r.json()[key] is flipped
    await admin.put("/api/settings", json={key: FLAGS_CONTRACT[key]})


@requires_db
async def test_runtime_fills_exec_ctx(rt: Any, admin: httpx.AsyncClient) -> None:
    from netmon.infra.collector.runtime import SOURCE_CTX_KEYS, InfraCollector
    from netmon.infra.winrm import auth as winrm_auth

    vals = {
        "infra_rest_page_size": 777,
        "infra_rest_server_timeout_s": 33,
        "infra_rest_cursor_lookback_s": 1200,
        "infra_winrm_max_envelope_bytes": 200_000,
        "infra_winrm_max_elements": 42,
        "infra_eventlog_lookback_s": 300,
        "infra_winrm_perf_timeout_s": 90,  # [win-preview]
        "infra_encrypted_transport_only": False,  # [1.11 stage D] read as infra_winrm_https_only
        "infra_ntlm_allowed": True,
        "infra_collect_threads_winrm": 3,
        "infra_ssh_connect_timeout_s": 12,  # [1.11 stage E]
        "infra_ssh_command_timeout_s": 25,
        "infra_redfish_timeout_s": 11,
        "infra_redfish_max_members": 99,
        "infra_ipmi_timeout_s": 7,
        "infra_ipmi_retries": 2,
        "infra_ipmi_max_processes": 3,
        "infra_ipmi_backend": "pyghmi",  # [1.11]
    }
    r = await admin.put("/api/settings", json=vals)
    assert r.status_code == 200, r.text
    try:
        c = InfraCollector(rt, clock=lambda: 1000.0)
        await c.load_settings()
        ctx = c.exec_ctx()
        from netmon.services.settings import MERGED_PROTECTIONS

        for field, key in SOURCE_CTX_KEYS.items():
            want = vals[MERGED_PROTECTIONS[key][0]] if key in MERGED_PROTECTIONS else vals[key]
            assert getattr(ctx, field) == want, field
        assert winrm_auth._THREADS == 3  # noqa: SLF001
        await c.end()
    finally:
        await admin.put(
            "/api/settings",
            json={
                **{k: None for k in ("infra_collect_threads_winrm",)},
                "infra_rest_page_size": 1000,
                "infra_rest_server_timeout_s": 15,
                "infra_rest_cursor_lookback_s": 900,
                "infra_winrm_max_envelope_bytes": 512_000,
                "infra_winrm_max_elements": 100,
                "infra_eventlog_lookback_s": 900,
                "infra_winrm_perf_timeout_s": 60,
                **{k: LIMITS_CONTRACT[k][0] for k in LIMITS_CONTRACT if "_ssh_" in k},
                **{k: LIMITS_CONTRACT[k][0] for k in LIMITS_CONTRACT if "_redfish_" in k},
                **{k: LIMITS_CONTRACT[k][0] for k in LIMITS_CONTRACT if "_ipmi_" in k},
                "infra_encrypted_transport_only": True,
                "infra_ntlm_allowed": False,
                "infra_ipmi_backend": "auto",
            },
        )


# ---------------------------------------------------------------- gate and capabilities
class _Features:
    def __init__(self, on: set[str]) -> None:
        self.on = on

    def enabled(self, name: str) -> bool:
        return name in self.on


class _Rt:
    def __init__(self, on: set[str]) -> None:
        self.features = _Features(on)


def test_feature_gate() -> None:
    servers.require_servers(_Rt({"infra_servers"}))
    with pytest.raises(ApiError) as e:
        servers.require_servers(_Rt({"infra_storage"}))
    assert e.value.status == 409 and e.value.details == [{"feature": "infra_servers"}]


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    caps.reset()

    def set_(
        windows: bool = True, container: bool = False, sspi: bool = True, ident: Any = None
    ) -> None:
        caps.reset()
        monkeypatch.setattr(caps, "is_windows", lambda: windows)
        monkeypatch.setattr(caps, "in_container", lambda: container)
        monkeypatch.setattr(caps, "sspi_importable", lambda: sspi)
        monkeypatch.setattr(caps, "service_identity", lambda: ident)

    yield set_
    caps.reset()


@pytest.mark.parametrize(
    ("kw", "available", "reason"),
    [
        ({"windows": False}, False, "not_windows"),
        ({"windows": False, "container": True}, False, "container"),
        ({"sspi": False}, False, "sspi_missing"),
        ({"ident": caps.Identity("NT AUTHORITY\\SYSTEM", "S-1-5-18", False)}, False,
         "builtin_account"),
        ({"ident": caps.Identity("SRV1\\svc", "S-1-5-21-1", False)}, False, "not_domain_account"),
        ({"ident": caps.Identity("CORP\\netmon$", "S-1-5-21-9", True)}, True, None),
    ],
)  # fmt: skip
def test_service_identity_capability(
    stub: Any, kw: dict[str, Any], available: bool, reason: str | None
) -> None:
    stub(**kw)
    got = caps.service_identity_capability()
    assert (got["available"], got["reason"]) == (available, reason)
    if available:
        caps.require_service_identity()
    else:
        with pytest.raises(ApiError) as e:
            caps.require_service_identity()
        assert e.value.status == 422 and e.value.code == "not_available_here"
        d = e.value.details[0]
        assert d["reason"] == reason and set(d["message_l10n"]) == {"en", "he"}


def test_evaluated_once(stub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    stub(ident=caps.Identity("CORP\\netmon$", "S-1-5-21-9", True))
    assert caps.service_identity_capability()["available"] is True
    monkeypatch.setattr(caps, "is_windows", lambda: False)  # a change needs a restart
    assert caps.service_identity_capability()["available"] is True


@requires_db
async def test_kinds_capabilities(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, stub: Any
) -> None:
    rt.features.values["infra_storage"] = True
    try:
        r = await admin.get("/api/infra/kinds")
        # [1.11 stage D] no infra_servers toggle: the capabilities are always listed
        assert r.status_code == 200 and "winrm_service_identity" in r.json()["capabilities"]
        stub(ident=caps.Identity("CORP\\netmon$", "S-1-5-21-9", True))
        got = (await admin.get("/api/infra/kinds")).json()["capabilities"]
        assert got["winrm_service_identity"] == {
            "available": True,
            "reason": None,
            "identity": "CORP\\netmon$",
        }
        assert set(got["winrm_kerberos"]) == {"available", "reason"}
        v = (await viewer.get("/api/infra/kinds")).json()["capabilities"]
        assert v["winrm_service_identity"]["identity"] is None
        stub(windows=False)  # this host: Linux
        got = (await admin.get("/api/infra/kinds")).json()["capabilities"]
        assert got["winrm_service_identity"]["reason"] == "not_windows"
    finally:
        rt.features.values.pop("infra_storage", None)
        rt.features.values.pop("infra_servers", None)
