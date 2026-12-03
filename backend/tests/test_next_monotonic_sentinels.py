"""[next] "never" timestamps compared with time.monotonic() are -inf, not 0.0.

time.monotonic() has an arbitrary epoch (time since boot on Linux, since boot on Windows), so
on a host up for less than a cache TTL `monotonic() - 0.0 < TTL` and a never-filled cache
looks fresh. Every test pins monotonic() to a small value (a host up for 1-2 seconds).
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon.assistant.features import correlate
from netmon.auth import ldap, oidc
from netmon.flows import service as flows

SMALL = 1.0  # seconds since boot


def _pin(monkeypatch: pytest.MonkeyPatch, module: Any, value: float = SMALL) -> list[float]:
    now = [value]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    return now


# ---------------------------------------------------------------- auth/oidc.py
def test_oidc_cache_sentinels_are_never() -> None:
    c = oidc._Cache()  # noqa: SLF001
    assert c.discovery_at == -math.inf and c.jwks_at == -math.inf
    # whatever the clock reads, a never-fetched cache is older than any TTL
    assert SMALL - c.jwks_at >= oidc.JWKS_TTL_S
    assert SMALL - c.jwks_at >= oidc.JWKS_REFETCH_MIN_S


async def test_oidc_fetches_on_a_fresh_host_and_then_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NETMON_OIDC_AUTHORITY", "https://login.example.test")
    _pin(monkeypatch, oidc)
    hits = {"disc": 0, "keys": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            hits["disc"] += 1
            base = "https://login.example.test/t"
            return httpx.Response(200, json={"authorization_endpoint": f"{base}/a",
                                             "token_endpoint": f"{base}/t",
                                             "jwks_uri": f"{base}/keys"})  # fmt: skip
        hits["keys"] += 1
        return httpx.Response(200, json={"keys": [{"kid": "k1", "kty": "RSA"}]})

    c = oidc.OidcClient()
    c.transport = httpx.MockTransport(handler)
    assert set(await c.jwks("t")) == {"k1"}
    assert hits == {"disc": 1, "keys": 1}
    assert set(await c.jwks("t")) == {"k1"}
    assert hits == {"disc": 1, "keys": 1}  # cached: fetched at 1.0, still < TTL
    # an unknown kid right after the first fetch: the 60 s / 5 min refetch limits count from
    # the real fetch time, not from the never-fetched sentinel
    assert set(await c.jwks("t", force=True, kid="k9")) == {"k1"}
    assert hits["keys"] == 1


# ---------------------------------------------------------------- auth/ldap.py
def test_ldap_last_good_on_a_fresh_host(monkeypatch: pytest.MonkeyPatch) -> None:
    now = _pin(monkeypatch, ldap)
    a, b = ldap._Target("a.example.test", 389), ldap._Target("b.example.test", 389)  # noqa: SLF001
    lg = ldap._LastGood()  # noqa: SLF001
    assert lg._at == -math.inf  # noqa: SLF001
    # a label without a `remember` time (never) is never "recent"
    lg._label = b.label  # noqa: SLF001
    assert lg.order([a, b]) == [a, b]
    lg.remember(b.label)
    assert lg.order([a, b]) == [b, a]
    now[0] += ldap.LAST_GOOD_S + 1
    assert lg.order([a, b]) == [a, b]


# ---------------------------------------------------------------- flows/service.py
def test_flows_direction_warning_on_a_fresh_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin(monkeypatch, flows)
    ex = flows.Exporter(address="192.0.2.1", state="active")
    assert ex.egress_at == -math.inf and ex.ingress_at == -math.inf
    flags = flows.FlowCollector.exporter_flags(None, ex)  # type: ignore[arg-type]
    assert flags["both_directions_warning"] is False  # never saw either direction
    ex.ingress_at = SMALL
    assert flows.FlowCollector.exporter_flags(None, ex)["both_directions_warning"] is False  # type: ignore[arg-type]
    ex.egress_at = SMALL
    assert flows.FlowCollector.exporter_flags(None, ex)["both_directions_warning"] is True  # type: ignore[arg-type]


# ---------------------------------------------------------------- assistant/features/correlate.py
async def test_correlation_graph_rebuilt_on_a_fresh_host(monkeypatch: pytest.MonkeyPatch) -> None:
    now = _pin(monkeypatch, correlate, 2.0)
    from netmon.services import status as status_mod

    loads: list[int] = []

    async def fake_inventory(_session: Any) -> Any:
        loads.append(1)
        return SimpleNamespace(devices={})

    class FakeSession:
        async def execute(self, *_a: Any, **_k: Any) -> list[Any]:
            return []

    monkeypatch.setattr(status_mod, "load_inventory", fake_inventory)
    svc = correlate.CorrelationService(rt=None)
    assert svc._graph_at == -math.inf  # noqa: SLF001
    stale = correlate.Graph.build({}, [], {})
    svc._graph = stale  # noqa: SLF001 - a graph without a build time is never fresh
    g = await svc.graph(FakeSession())
    assert loads == [1] and g is not stale
    assert await svc.graph(FakeSession()) is g and loads == [1]  # fresh: cached
    svc.invalidate()
    assert svc._graph_at == -math.inf  # noqa: SLF001
    await svc.graph(FakeSession())
    assert loads == [1, 1]
    now[0] += correlate.GRAPH_TTL_S
    await svc.graph(FakeSession())
    assert len(loads) == 3
