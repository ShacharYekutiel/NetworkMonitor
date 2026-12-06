"""[infra-S1] every [infra-S1] vSphere route answers `409 feature_disabled` while
`infra_virtualization` is OFF, before any validation: an invalid body, an invalid path
parameter or an invalid query never turns it into a 422 (CI defect on e520db3,
i14-vmware-off.spec.ts: `POST .../promotion-rules/preview` answered 422)."""

from __future__ import annotations

import re
from typing import Any

import httpx
from fastapi.routing import APIRoute

from tests.conftest import requires_db

pytestmark = requires_db

PREFIXES = ("/api/infra/vsphere", "/api/infra/objects")
BAD_BODY = {"bogus": 1, "match": "not an object", "object_ids": "x", "group_id": "x"}


def s1_routes(app: Any) -> list[tuple[str, str]]:
    """Walks included routers too (FastAPI >= 0.165 keeps them as entries with an
    `original_router`)."""
    out: set[tuple[str, str]] = set()

    def walk(routes: Any) -> None:
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                walk(inner.routes)
            if isinstance(r, APIRoute) and r.path.startswith(PREFIXES):
                out.update((m, r.path) for m in r.methods - {"HEAD", "OPTIONS"})

    walk(app.routes)
    return sorted(out)


async def test_every_s1_route_off_is_409_before_validation(
    app: Any, admin: httpx.AsyncClient
) -> None:
    routes = s1_routes(app)
    # the families this test is about exist (a rename must not make it vacuous)
    paths = {p for _, p in routes}
    assert "/api/infra/vsphere/{binding_id}/promotion-rules/preview" in paths
    assert "/api/infra/objects/promote" in paths
    assert "/api/infra/vsphere/{binding_id}/hosts/confirm" in paths
    assert "/api/infra/vsphere/{binding_id}/privileges/accept" in paths
    for method, path in routes:
        for fill in ("999999", "not-an-int"):
            url = re.sub(r"\{[^}]+\}", fill, path) + "?limit=bad&page=-1"
            body = BAD_BODY if method in ("POST", "PUT", "PATCH") else None
            r = await admin.request(method, url, json=body)
            assert r.status_code == 409, (method, url, r.status_code, r.text)
            err = r.json()["error"]
            assert err["code"] == "feature_disabled", (method, url, err)
            assert {"feature": "infra_virtualization"} in err["details"], (method, url, err)
